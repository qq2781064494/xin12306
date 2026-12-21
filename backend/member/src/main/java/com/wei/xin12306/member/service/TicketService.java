package com.wei.xin12306.member.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import com.github.pagehelper.PageHelper;
import com.github.pagehelper.PageInfo;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.req.MemberTicketReq;
import com.wei.xin12306.common.req.MemberTicketBatchReq;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.SnowUtil;
import com.wei.xin12306.member.domain.Ticket;
import com.wei.xin12306.member.domain.TicketExample;
import com.wei.xin12306.member.mapper.TicketMapper;
import com.wei.xin12306.member.req.TicketQueryReq;
import com.wei.xin12306.member.resp.TicketQueryResp;
import jakarta.annotation.Resource;
import org.springframework.stereotype.Service;

import java.util.List;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Map;
import java.util.HashMap;
import java.util.TreeMap;

/** 车票服务，车票归属通过 member_id 强制隔离。 */
@Service
public class TicketService {
    @Resource
    private TicketMapper ticketMapper;

    @Resource
    private org.springframework.jdbc.core.JdbcTemplate jdbc;

    /** The unique receipt serializes duplicates; any passenger failure rolls back the whole batch. */
    @org.springframework.transaction.annotation.Transactional
    public void saveBatch(com.wei.xin12306.common.req.MemberTicketBatchReq req) {
        String hash = payloadHash(req);
        int inserted = TicketWriteTiming.measure("member.receipt.claim",
                () -> jdbc.update("INSERT IGNORE INTO ticket_receipt(order_id,payload_hash,created_at) VALUES(?,?,NOW(3))",
                        req.getOrderId(), hash));
        var receipt = TicketWriteTiming.measure("member.receipt.read",
                () -> jdbc.queryForMap("SELECT payload_hash,state FROM ticket_receipt WHERE order_id=? FOR UPDATE", req.getOrderId()));
        if ("C".equals(receipt.get("state"))) { throw new IllegalArgumentException("Order was closed before issuance"); }
        String existing = receipt.get("payload_hash").toString();
        if (!hash.equals(existing)) {
            throw new IllegalArgumentException("Order replay payload differs");
        }
        if (inserted == 0) {
            return;
        }
        for (MemberTicketReq ticket : req.getTickets()) {
            save(ticket);
        }
    }

    @org.springframework.transaction.annotation.Transactional(isolation = org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public void saveOrders(List<MemberTicketBatchReq> requests) {
        Map<Long, MemberTicketBatchReq> orders = new TreeMap<>();
        Map<Long, String> hashes = new HashMap<>();
        for (var request : requests) {
            if (orders.putIfAbsent(request.getOrderId(), request) != null) {
                throw new IllegalArgumentException("Duplicate order in dispatch batch");
            }
            // Compute the payload digest before taking any receipt locks.
            hashes.put(request.getOrderId(), payloadHash(request));
        }
        Map<Long, Receipt> existing = new HashMap<>();
        String ids = String.join(",", Collections.nCopies(orders.size(), "?"));
        TicketWriteTiming.measure("member.receipt.multi.read", orders.size(), () -> {
            jdbc.query("SELECT order_id,payload_hash,state FROM ticket_receipt WHERE order_id IN (" + ids
                    + ") ORDER BY order_id FOR UPDATE", rs -> {
                existing.put(rs.getLong("order_id"), new Receipt(rs.getString("payload_hash"), rs.getString("state")));
            }, orders.keySet().toArray());
            return null;
        });
        List<Object> receipts = new ArrayList<>();
        List<Ticket> tickets = new ArrayList<>();
        for (var request : orders.values()) {
            String hash = hashes.get(request.getOrderId());
            Receipt saved = existing.get(request.getOrderId());
            if (saved != null) {
                if (!"S".equals(saved.state()) || !hash.equals(saved.hash())) {
                    throw new IllegalArgumentException("Order closed or replay payload differs");
                }
                continue;
            }
            Collections.addAll(receipts, request.getOrderId(), hash);
            request.getTickets().forEach(ticket -> tickets.add(newTicket(ticket)));
        }
        if (tickets.isEmpty()) { return; }
        // A strict primary-key insert arbitrates a race with closure or another dispatcher for a missing receipt.
        // The receipt and all its tickets commit together, so a retry sees either a complete issuance or no issuance.
        int receiptCount = receipts.size() / 2;
        String values = String.join(",", Collections.nCopies(receiptCount, "(?,?,NOW(3))"));
        int inserted = TicketWriteTiming.measure("member.receipt.multi.insert", receiptCount, () -> jdbc.update(
                "INSERT INTO ticket_receipt(order_id,payload_hash,created_at) VALUES " + values, receipts.toArray()));
        if (inserted != receiptCount || TicketWriteTiming.measure("member.ticket.multi.insert", tickets.size(),
                () -> ticketMapper.insertMany(tickets)) != tickets.size()) {
            throw new IllegalStateException("Incomplete Member ticket batch");
        }
        TicketWriteTiming.trackCommit(receiptCount);
    }

    private static String payloadHash(MemberTicketBatchReq request) {
        return cn.hutool.crypto.digest.DigestUtil.sha256Hex(com.alibaba.fastjson.JSON.toJSONString(request));
    }

    private record Receipt(String hash, String state) { }

    /** True means issuance already committed; false is a durable prohibition on any future issuance. */
    @org.springframework.transaction.annotation.Transactional
    public boolean closeUnissued(Long orderId) {
        if (orderId == null || orderId <= 0) { throw new IllegalArgumentException("Invalid order ID"); }
        jdbc.update("INSERT IGNORE INTO ticket_receipt(order_id,payload_hash,created_at,state) VALUES(?,?,NOW(3),'C')",
                orderId, cn.hutool.crypto.digest.DigestUtil.sha256Hex("closed:" + orderId));
        String state = jdbc.queryForObject("SELECT state FROM ticket_receipt WHERE order_id=? FOR UPDATE", String.class, orderId);
        if (!"S".equals(state) && !"C".equals(state)) { throw new IllegalStateException("Unknown ticket receipt state"); }
        return "S".equals(state);
    }

    public void save(MemberTicketReq req) {
        Ticket ticket = newTicket(req);
        TicketWriteTiming.measure("member.ticket.insert", () -> ticketMapper.insert(ticket));
    }

    private static Ticket newTicket(MemberTicketReq req) {
        Ticket ticket = BeanUtil.copyProperties(req, Ticket.class);
        // Legacy durable outbox payloads may predate explicit boarding/arrival dates.
        if (ticket.getDepartureDate() == null) { ticket.setDepartureDate(req.getTrainDate()); }
        if (ticket.getArrivalDate() == null) { ticket.setArrivalDate(req.getTrainDate()); }
        ticket.setId(SnowUtil.getSnowflakeNextId());
        ticket.setMemberId(req.getMemberId());
        ticket.setCreateTime(DateTime.now());
        ticket.setUpdateTime(DateTime.now());
        return ticket;
    }

    public PageResp<TicketQueryResp> queryList(TicketQueryReq req) {
        TicketExample example = new TicketExample();
        example.createCriteria().andMemberIdEqualTo(LoginMemberContext.getId());
        return queryTickets(req, example);
    }

    /** 管理端独立查询全部会员车票，可按会员ID筛选，不借用任何会员身份。 */
    public PageResp<TicketQueryResp> queryAdminList(TicketQueryReq req) {
        TicketExample example = new TicketExample();
        if (req.getMemberId() != null) {
            example.createCriteria().andMemberIdEqualTo(req.getMemberId());
        }
        return queryTickets(req, example);
    }

    private PageResp<TicketQueryResp> queryTickets(TicketQueryReq req, TicketExample example) {
        example.setOrderByClause("id desc");
        PageHelper.startPage(req.getPage(), req.getSize());
        List<Ticket> tickets = ticketMapper.selectByExample(example);
        PageInfo<Ticket> info = new PageInfo<>(tickets);
        PageResp<TicketQueryResp> result = new PageResp<>();
        result.setTotal(info.getTotal());
        result.setList(BeanUtil.copyToList(tickets, TicketQueryResp.class));
        return result;
    }
}
