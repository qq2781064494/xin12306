package com.wei.xin12306.business.service;

import com.wei.xin12306.business.domain.ConfirmOrder;
import com.wei.xin12306.business.domain.DailyTrainSeat;
import com.wei.xin12306.business.domain.DailyTrainTicket;
import com.wei.xin12306.business.service.BatchSeatReservationService.StockRange;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import com.wei.xin12306.business.mapper.DailyTrainSeatMapper;
import com.wei.xin12306.business.mapper.cust.DailyTrainTicketMapperCust;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.common.req.MemberTicketReq;
import com.wei.xin12306.common.req.MemberTicketBatchReq;
import jakarta.annotation.Resource;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;

import static com.wei.xin12306.business.config.AdmissionProfile.time;

@Service
public class AfterConfirmOrderService {
    @Resource
    private TicketOutboxService ticketOutbox;

    @Resource
    private DailyTrainSeatMapper dailyTrainSeatMapper;

    @Resource
    private DailyTrainTicketMapperCust dailyTrainTicketMapperCust;

    @Resource
    private ConfirmOrderMapper confirmOrderMapper;

    @Resource
    private org.springframework.jdbc.core.JdbcTemplate jdbc;

    /** 同一笔订单先锁座位再锁区间，任何失败都要一起回滚座位、库存、待办和状态。 */
    @Transactional(rollbackFor = Exception.class)
    public void afterDoConfirm(DailyTrainTicket route, List<DailyTrainSeat> seats,
                               List<ConfirmOrderTicketReq> tickets, ConfirmOrder confirmOrder) throws Exception {
        int from = route.getStartIndex(), to = route.getEndIndex();
        if (from < 0 || from >= to || seats.isEmpty() || seats.size() != tickets.size()) {
            throw new IllegalStateException("无效的购票区间或选座数量");
        }
        // 乘客顺序可能与座位顺序相反。与批占座和补偿一致按主键取得座位锁，但不改变载荷顺序。
        for (var seat : seats.stream().sorted(Comparator.comparing(DailyTrainSeat::getId)).toList()) {
            int rows = time("seat.bitmap", () -> dailyTrainSeatMapper.updateSellIfMatches(
                    seat.getId(), seat.getSellBeforeUpdate(), seat.getSell(), new Date()));
            if (rows != 1) { throw new IllegalStateException("座位状态已变化，取消本次出票并重新选座"); }
        }

        record Group(Date date, String code, String type, StockRange range) { }
        var quantities = new LinkedHashMap<Group, Integer>();
        var ticketBatch = new ArrayList<MemberTicketReq>(seats.size());
        for (int j = 0; j < seats.size(); j++) {
            var seat = seats.get(j);
            var range = StockRange.affected(seat.getSell(), from, to);
            quantities.merge(new Group(seat.getDate(), seat.getTrainCode(), seat.getSeatType(), range), 1, Integer::sum);
            ticketBatch.add(ticketFor(confirmOrder, route, seat, tickets.get(j)));
        }
        // 各组依次锁读并扣减。不同边界若部分重叠，后组会读取前组扣减后的库存。
        quantities.forEach((group, quantity) -> {
            var range = group.range();
            var inventory = time("seat.inventory.lock", quantity, () -> dailyTrainTicketMapperCust.lockAffected(
                    group.date(), group.code(), group.type(), range.minStart(), to - 1, from + 1, range.maxEnd()));
            int first = time("seat.inventory.metadata", quantity, () -> jdbc.queryForObject(
                    "SELECT MIN(`index`) FROM daily_train_station WHERE date=? AND train_code=?",
                    Integer.class, group.date(), group.code()));
            int expected = range.expected(first, from, to);
            if (expected == 0 || inventory.size() != expected || inventory.stream().anyMatch(v -> v == null || v < quantity)) {
                throw new IllegalStateException("余票库存不足或席别无效");
            }
            if (range.debit(jdbc, group.date(), group.code(), group.type(), first, from, to, quantity) != expected) {
                throw new IllegalStateException("余票库存不足，无法完成扣减");
            }
        });
        // Reserve all passengers and the durable delivery payload atomically; no remote call under DB locks.
        var batch = new MemberTicketBatchReq();
        batch.setOrderId(confirmOrder.getId());
        batch.setTickets(ticketBatch);
        time("seat.outbox", () -> {
            jdbc.update("INSERT INTO ticket_outbox(order_id,payload,next_attempt) VALUES(?,?,NOW(3))",
                    confirmOrder.getId(), com.alibaba.fastjson.JSON.toJSONString(batch));
            if (confirmOrderMapper.updateStatusFromPending(confirmOrder.getId(), "W", new Date()) != 1) {
                throw new IllegalStateException("订单状态已变化，不能提交出票预留");
            }
        });
        ticketOutbox.wakeAfterCommit();
    }

    /** Build the same durable Member payload for single and batch reservations. */
    static MemberTicketReq ticketFor(ConfirmOrder order, DailyTrainTicket route, DailyTrainSeat seat,
                                     ConfirmOrderTicketReq passenger) {
        var ticket = new MemberTicketReq();
        ticket.setMemberId(order.getMemberId());
        ticket.setPassengerId(passenger.getPassengerId());
        ticket.setPassengerName(passenger.getPassengerName());
        ticket.setTrainDate(route.getDate());
        // Keep the original run date for inventory/replays and carry actual passenger dates separately.
        ticket.setDepartureDate(route.getDepartureDate() == null ? route.getDate() : route.getDepartureDate());
        ticket.setArrivalDate(route.getArrivalDate() == null ? route.getDate() : route.getArrivalDate());
        ticket.setTrainCode(route.getTrainCode());
        ticket.setCarriageIndex(seat.getCarriageIndex());
        ticket.setSeatRow(seat.getRow());
        ticket.setSeatCol(seat.getCol());
        ticket.setStartStation(route.getStart());
        ticket.setStartTime(route.getStartTime());
        ticket.setEndStation(route.getEnd());
        ticket.setEndTime(route.getEndTime());
        ticket.setSeatType(seat.getSeatType());
        return ticket;
    }
}
