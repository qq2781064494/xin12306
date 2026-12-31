package com.wei.xin12306.member.controller.feign;

import com.wei.xin12306.common.req.MemberTicketReq;
import com.wei.xin12306.common.req.MemberTicketDispatchReq;
import com.wei.xin12306.common.req.PassengerOwnershipReq;
import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.member.service.TicketService;
import com.wei.xin12306.member.service.TicketWriteTiming;
import jakarta.annotation.Resource;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** 供 business 异步订单流程保存已出票车票的内部接口。 */
@RestController
@RequestMapping("/feign/ticket")
public class FeignTicketController {
    @Resource
    private TicketService ticketService;

    /** The service credential protects this issuance/closure serialization boundary. */
    @PostMapping("/close-unissued/{orderId}")
    public CommonResp<Boolean> closeUnissued(@org.springframework.web.bind.annotation.PathVariable Long orderId) {
        return new CommonResp<>(ticketService.closeUnissued(orderId));
    }

    @jakarta.annotation.Resource private org.springframework.jdbc.core.JdbcTemplate jdbc;

    /** 单笔沿用原错误分类：空集合等属于请求错误，空 ID、缺失或其他会员的乘客属于归属错误。 */
    @PostMapping("/validate-passengers")
    public CommonResp<Object> validatePassengers(@RequestBody PassengerOwnershipReq req) {
        if (req.memberId() == null || req.passengerIds() == null || req.passengerIds().isEmpty() || req.passengerIds().size() > 5) {
            throw new IllegalArgumentException("Invalid passenger set");
        }
        // 单人保留原主键查询，避免构建批次的集合和映射；多人复用批量归属判断。
        boolean owned = req.passengerIds().size() == 1
                ? Integer.valueOf(1).equals(jdbc.queryForObject("SELECT COUNT(*) FROM passenger WHERE id=? AND member_id=?",
                        Integer.class, req.passengerIds().get(0), req.memberId()))
                : belongsToMember(req, loadOwners(new LinkedHashSet<>(req.passengerIds())));
        if (!owned) {
            throw new IllegalArgumentException("Passenger does not belong to member");
        }
        return new CommonResp<>();
    }

    /** Share one indexed query, then verify ownership independently for each order. */
    @PostMapping("/validate-passengers-batch")
    public CommonResp<List<Boolean>> validatePassengersBatch(@RequestBody List<PassengerOwnershipReq> requests) {
        if (requests.isEmpty() || requests.size() > 32) {
            throw new IllegalArgumentException("Invalid ownership batch size");
        }
        Set<Long> ids = new LinkedHashSet<>();
        for (PassengerOwnershipReq request : requests) {
            if (validPassengerSet(request)) { ids.addAll(request.passengerIds()); }
        }
        Map<Long, Long> owners = loadOwners(ids);
        return new CommonResp<>(requests.stream().map(request -> validPassengerSet(request)
                && belongsToMember(request, owners)).toList());
    }

    // 仅查询时去重；逐单按原输入判断，避免重复 ID、不同会员请求共用同一判定结果。
    private Map<Long, Long> loadOwners(Set<Long> ids) {
        Map<Long, Long> owners = new HashMap<>();
        if (!ids.isEmpty()) {
            String placeholders = String.join(",", Collections.nCopies(ids.size(), "?"));
            jdbc.query("SELECT id,member_id FROM passenger WHERE id IN (" + placeholders + ")",
                    rs -> { owners.put(rs.getLong("id"), rs.getLong("member_id")); }, ids.toArray());
        }
        return owners;
    }

    private static boolean belongsToMember(PassengerOwnershipReq request, Map<Long, Long> owners) {
        for (Long id : request.passengerIds()) {
            if (!request.memberId().equals(owners.get(id))) { return false; }
        }
        return true;
    }

    private static boolean validPassengerSet(PassengerOwnershipReq request) {
        return request != null && request.memberId() != null && request.passengerIds() != null
                && !request.passengerIds().isEmpty() && request.passengerIds().size() <= 5
                && request.passengerIds().stream().allMatch(java.util.Objects::nonNull);
    }

    /** Retrying the same order returns its previously committed result. */
    @PostMapping("/batch")
    public CommonResp<Object> saveBatch(@Valid @RequestBody com.wei.xin12306.common.req.MemberTicketBatchReq req) {
        // Time the transaction proxy as well, so the result includes the commit.
        return TicketWriteTiming.measure("member.ticket.transaction", () -> {
            ticketService.saveBatch(req);
            return new CommonResp<>();
        });
    }

    @PostMapping("/batch-orders")
    public CommonResp<Object> saveOrders(@Valid @RequestBody MemberTicketDispatchReq request) {
        return TicketWriteTiming.measure("member.ticket.multi.transaction", request.orders().size(), () -> {
            ticketService.saveOrders(request.orders());
            return new CommonResp<>();
        });
    }

    @PostMapping("/save")
    public CommonResp<Object> save(@Valid @RequestBody MemberTicketReq req) {
        ticketService.save(req);
        return new CommonResp<>();
    }
}
