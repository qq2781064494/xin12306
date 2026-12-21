package com.wei.xin12306.business.service;

import com.wei.xin12306.business.domain.ConfirmOrder;
import com.wei.xin12306.business.domain.DailyTrainSeat;
import com.wei.xin12306.business.domain.DailyTrainTicket;
import com.wei.xin12306.business.enums.ConfirmOrderStatusEnum;
import com.wei.xin12306.business.feign.MemberFeign;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import com.wei.xin12306.business.mapper.DailyTrainSeatMapper;
import com.wei.xin12306.business.mapper.cust.DailyTrainTicketMapperCust;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.common.req.MemberTicketReq;
import com.wei.xin12306.common.resp.CommonResp;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Date;
import java.util.List;

import static com.wei.xin12306.business.config.AdmissionProfile.time;

@Service
public class AfterConfirmOrderService {
    private static final Logger LOG = LoggerFactory.getLogger(AfterConfirmOrderService.class);

    @Resource
    private TicketOutboxService ticketOutbox;

    @Resource
    private DailyTrainSeatMapper dailyTrainSeatMapper;

    @Resource
    private DailyTrainTicketMapperCust dailyTrainTicketMapperCust;

    @Resource
    private MemberFeign memberFeign;

    @Resource
    private ConfirmOrderMapper confirmOrderMapper;

    @Resource
    private org.springframework.jdbc.core.JdbcTemplate jdbc;

    /**
     * 选中座位后事务处理：
     *  座位表修改售卖情况sell；
     *  余票详情表修改余票；
     *  为会员增加购票记录
     *  更新确认订单为成功
     */
    @Transactional(rollbackFor = Exception.class)
    // @GlobalTransactional
    public void afterDoConfirm(DailyTrainTicket dailyTrainTicket, List<DailyTrainSeat> finalSeatList, List<ConfirmOrderTicketReq> tickets, ConfirmOrder confirmOrder) throws Exception {
        // 座位、区间余票和订单状态必须在同一个本地事务中提交；任一步失败都回滚，
        // 避免出现座位已售但余票未扣，或余票已扣但订单没有成功的半成品状态。
        // LOG.info("seata全局事务ID: {}", RootContext.getXID());
        List<MemberTicketReq> ticketBatch = new java.util.ArrayList<>();
        for (int j = 0; j < finalSeatList.size(); j++) {
            DailyTrainSeat dailyTrainSeat = finalSeatList.get(j);
            // 选座后的售卖状态必须基于仍未变化的旧值写入，避免并发请求覆盖彼此的座位占用。
            int seatRows = time("seat.bitmap", () -> dailyTrainSeatMapper.updateSellIfMatches(
                    dailyTrainSeat.getId(), dailyTrainSeat.getSellBeforeUpdate(),
                    dailyTrainSeat.getSell(), new Date()));
            if (seatRows != 1) {
                throw new IllegalStateException("座位状态已变化，取消本次出票并重新选座");
            }

            // 计算这个站卖出去后，影响了哪些站的余票库存
            // 参照2-3节 如何保证不超卖、不少卖，还要能承受极高的并发 10:30左右
            // 影响的库存：本次选座之前没卖过票的，和本次购买的区间有交集的区间
            // 假设10个站，本次买4~7站
            // 原售：001000001
            // 购买：000011100
            // 新售：001011101
            // 影响：XXX11111X
            // Integer startIndex = 4;
            // Integer endIndex = 7;
            // Integer minStartIndex = startIndex - 往前碰到的最后一个0;
            // Integer maxStartIndex = endIndex - 1;
            // Integer minEndIndex = startIndex + 1;
            // Integer maxEndIndex = endIndex + 往后碰到的最后一个0;
            Integer startIndex = dailyTrainTicket.getStartIndex();
            Integer endIndex = dailyTrainTicket.getEndIndex();
            char[] chars = dailyTrainSeat.getSell().toCharArray();
            Integer maxStartIndex = endIndex - 1;
            Integer minEndIndex = startIndex + 1;
            Integer minStartIndex = 0;
            for (int i = startIndex - 1; i >= 0; i--) {
                char aChar = chars[i];
                if (aChar == '1') {
                    minStartIndex = i + 1;
                    break;
                }
            }
            LOG.info("影响出发站区间：" + minStartIndex + "-" + maxStartIndex);

            Integer maxEndIndex = dailyTrainSeat.getSell().length();
            for (int i = endIndex; i < dailyTrainSeat.getSell().length(); i++) {
                char aChar = chars[i];
                if (aChar == '1') {
                    maxEndIndex = i;
                    break;
                }
            }
            LOG.info("影响到达站区间：" + minEndIndex + "-" + maxEndIndex);

            // 全部区间库存必须可扣减，否则不能提交部分区间的更新。
            int fromMin = minStartIndex;
            int toMax = maxEndIndex;
            List<Integer> inventories = time("seat.inventory.lock", () -> dailyTrainTicketMapperCust.lockAffected(
                    dailyTrainSeat.getDate(), dailyTrainSeat.getTrainCode(), dailyTrainSeat.getSeatType(),
                    fromMin, maxStartIndex, minEndIndex, toMax));
            // Count the complete expected interval set, excluding station zero when indices begin at one.
            int firstStation = time("seat.inventory.metadata",
                    () -> jdbc.queryForObject("SELECT MIN(`index`) FROM daily_train_station WHERE date=? AND train_code=?",
                            Integer.class, dailyTrainSeat.getDate(), dailyTrainSeat.getTrainCode()));
            int expectedIntervals = 0;
            for (int from = Math.max(firstStation, minStartIndex); from <= maxStartIndex; from++) {
                for (int to = minEndIndex; to <= maxEndIndex; to++) {
                    if (from < to) { expectedIntervals++; }
                }
            }
            if (inventories.size() != expectedIntervals || inventories.isEmpty() || inventories.stream().anyMatch(value -> value == null || value <= 0)) {
                throw new IllegalStateException("余票库存不足或席别无效");
            }
            int affectedRows = time("seat.inventory.update", () -> dailyTrainTicketMapperCust.updateCountBySell(
                    dailyTrainSeat.getDate(),
                    dailyTrainSeat.getTrainCode(),
                    dailyTrainSeat.getSeatType(),
                    fromMin,
                    maxStartIndex,
                    minEndIndex,
                    toMax));
            // 更新行数为 0 说明库存不足，抛出异常让本地事务回滚座位占用。
            if (affectedRows != inventories.size()) {
                throw new IllegalStateException("余票库存不足，无法完成扣减");
            }

            ticketBatch.add(ticketFor(confirmOrder, dailyTrainTicket, dailyTrainSeat, tickets.get(j)));
        }
        // Reserve all passengers and the durable delivery payload atomically; no remote call under DB locks.
        com.wei.xin12306.common.req.MemberTicketBatchReq batch = new com.wei.xin12306.common.req.MemberTicketBatchReq();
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
