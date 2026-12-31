package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.collection.CollUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.util.EnumUtil;
import cn.hutool.core.util.StrUtil;
import com.alibaba.csp.sentinel.annotation.SentinelResource;
import com.alibaba.csp.sentinel.slots.block.BlockException;
import com.alibaba.fastjson.JSON;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.business.domain.ConfirmOrder;
import com.wei.xin12306.business.domain.ConfirmOrderExample;
import com.wei.xin12306.business.domain.DailyTrainSeat;
import com.wei.xin12306.business.domain.DailyTrainTicket;
import com.wei.xin12306.business.dto.ConfirmOrderMQDto;
import com.wei.xin12306.business.enums.ConfirmOrderStatusEnum;
import com.wei.xin12306.business.enums.SeatColEnum;
import com.wei.xin12306.business.enums.SeatTypeEnum;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import com.wei.xin12306.business.req.ConfirmOrderDoReq;
import com.wei.xin12306.business.req.ConfirmOrderQueryReq;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.business.resp.ConfirmOrderQueryResp;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.resp.PageResp;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.TimeUnit;
import java.util.UUID;

import static com.wei.xin12306.business.config.AdmissionProfile.time;

@Service
public class ConfirmOrderService {

    private static final int MAX_PAGES = 24;
    private static final Logger LOG = LoggerFactory.getLogger(ConfirmOrderService.class);

    @Resource private org.springframework.transaction.support.TransactionTemplate orderTx;
    @Resource private org.springframework.jdbc.core.JdbcTemplate jdbc;
    @org.springframework.beans.factory.annotation.Value("${orders.max-processing-attempts:5}")
    private int maxProcessingAttempts;

    @Resource private ConfirmOrderMapper confirmOrderMapper;
    @Resource private DailyTrainTicketService dailyTrainTicketService;
    @Resource private DailyTrainCarriageService dailyTrainCarriageService;
    @Resource private DailyTrainSeatService dailyTrainSeatService;
    @Resource private AfterConfirmOrderService afterConfirmOrderService;
    @Resource private BatchSeatReservationService batchSeatReservation;
    @Resource private SeatWorkSignals signals;

    @Autowired private StringRedisTemplate redisTemplate;
    @Autowired private SkTokenService skTokenService;

    public void save(ConfirmOrderDoReq req) {
        DateTime now = DateTime.now();
        ConfirmOrder confirmOrder = BeanUtil.copyProperties(req, ConfirmOrder.class);
        AdminRows.save(confirmOrder, now, confirmOrderMapper::insert, confirmOrderMapper::updateByPrimaryKey);
    }

    public PageResp<ConfirmOrderQueryResp> queryList(ConfirmOrderQueryReq req) {
        var example = new ConfirmOrderExample();
        example.setOrderByClause("id desc");
        return PageQuery.mapped(req, ConfirmOrderQueryResp.class, () -> confirmOrderMapper.selectForDisplay(example));
    }

    public void delete(Long id) {
        confirmOrderMapper.deleteByPrimaryKey(id);
    }

    @SentinelResource(value = "doConfirm", blockHandler = "doConfirmBlock")
    public void doConfirm(ConfirmOrderMQDto dto) {
        // 消费线程本身就是异步边界；不能再叠加 @Async 导致消息提前确认。
        // 线程会接收下一趟车的通知，抢锁失败或释放异常也要清掉本次日志标识。
        try (var ignored = MDC.putCloseable("LOG_ID", dto.getLogId())) { processTrain(dto); }
    }

    private void processTrain(ConfirmOrderMQDto dto) {
        LOG.info("RocketMQ 异步出票开始：{}", dto);
        // 同一运行实例只允许持锁消费者处理，抢锁失败交给消息队列重试。
        String lockKey = SeatWorkSignals.key(dto);
        String lockOwner = UUID.randomUUID().toString();
        if (!Boolean.TRUE.equals(redisTemplate.opsForValue().setIfAbsent(lockKey, lockOwner, 60, TimeUnit.SECONDS))) {
            throw new IllegalStateException("订单处理锁竞争，等待消息重试");
        }
        try {
            // 每轮仍受时间和页数双重限制，最后一页无需为下一次查询等候。
            long turnDeadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(750);
            for (int batch = 0; batch < MAX_PAGES && System.nanoTime() < turnDeadline; batch++) {
                long started = signals.beforeRead(lockKey);
                List<ConfirmOrder> list = confirmOrderMapper.selectPendingWork(dto.getDate(), dto.getTrainCode());

                if (CollUtil.isEmpty(list)) { break; }
                reserveInOrder(list);
                if (batch + 1 < MAX_PAGES) { signals.afterPage(lockKey, list.size(), started, turnDeadline); }
            }
        } finally {
            // 锁可能已过期；只有持有相同随机令牌的消费者才能释放它。
            redisTemplate.execute(
                    new org.springframework.data.redis.core.script.DefaultRedisScript<>(
                            "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
                            Long.class),
                    java.util.Collections.singletonList(lockKey), lockOwner);
        }
    }

    private void reserveInOrder(List<ConfirmOrder> orders) {
        // Batch only adjacent compatible orders to retain the work list's ordering.
        var eligible = orders.stream().map(BatchSeatReservationService.AutomaticOrder::from).toList();
        for (int start = 0; start < orders.size();) {
            var first = eligible.get(start);
            int end = start + 1;
            while (first != null && end < orders.size() && eligible.get(end) != null
                    && first.sharesRouteAndType(eligible.get(end))) {
                end++;
            }
            if (end - start == 1 || !batchSeatReservation.reserve(eligible.subList(start, end))) {
                for (int index = start; index < end; index++) { reserveOne(orders.get(index)); }
            }
            start = end;
        }
    }

    private void reserveOne(ConfirmOrder order) {
        try {
            time("seat.reservation",
                    () -> orderTx.executeWithoutResult(status -> sell(order)));
        } catch (Exception error) {
            if (error instanceof BusinessException failure
                    && failure.getE() == BusinessExceptionEnum.CONFIRM_ORDER_TICKET_COUNT_ERROR) {
                // 事务回滚恢复 I；只有一次 I→E 能成功并退回额度。
                orderTx.executeWithoutResult(status -> {
                    int rows = jdbc.update("UPDATE confirm_order SET status='E',update_time=NOW(3) WHERE id=? AND status='I'", order.getId());
                    if (rows == 1) { skTokenService.refund(order.getId()); }
                });
            } else {
                LOG.error("Order {} could not reserve seats", order.getId(), error);
                recordProcessingFailure(order, error);
            }
        }
    }

    public void updateStatus(ConfirmOrder confirmOrder) {
        int rows = confirmOrderMapper.updateStatusFromPending(
                confirmOrder.getId(), confirmOrder.getStatus(), new Date());
        if (rows != 1) {
            LOG.warn("订单已不处于处理中，跳过终态更新，订单号：{}，目标状态：{}",
                    confirmOrder.getId(), confirmOrder.getStatus());
        }
    }

    /** Called only after the processing transaction rolled back; no seat or remote ticket has committed. */
    private void recordProcessingFailure(ConfirmOrder order, Exception error) {
        orderTx.executeWithoutResult(status -> {
            String current = jdbc.queryForObject("SELECT status FROM confirm_order WHERE id=? FOR UPDATE", String.class, order.getId());
            if (!"I".equals(current)) { return; }
            String detail = org.springframework.core.NestedExceptionUtils.getMostSpecificCause(error).toString();
            jdbc.update("INSERT INTO order_retry(order_id,attempts,next_attempt,last_error) VALUES(?,1,NOW(3),?) ON DUPLICATE KEY UPDATE attempts=attempts+1,last_error=VALUES(last_error)",
                    order.getId(), detail.substring(0, Math.min(500, detail.length())));
            int attempts = jdbc.queryForObject("SELECT attempts FROM order_retry WHERE order_id=?", Integer.class, order.getId());
            jdbc.update("UPDATE order_retry SET next_attempt=DATE_ADD(NOW(3),INTERVAL ? SECOND) WHERE order_id=?",
                    Math.min(60, 1 << Math.min(attempts, 6)), order.getId());
            if (attempts >= Math.max(1, maxProcessingAttempts)) {
                jdbc.update("UPDATE confirm_order SET status='F',update_time=NOW(3) WHERE id=? AND status='I'", order.getId());
                skTokenService.refund(order.getId());
                LOG.error("Order {} exhausted processing retries; transaction was rolled back and admission budget refunded", order.getId());
            }
        });
    }

    private void sell(ConfirmOrder confirmOrder) {
        // 数据库条件更新是订单幂等认领的最终保护，Redis 锁过期后仍只允许一个消费者处理。
        int claimed = time("seat.claim",
                () -> confirmOrderMapper.claimForProcessing(confirmOrder.getId(), new Date()));
        if (claimed != 1) {
            LOG.info("订单已被其他消费者认领或处理，跳过，订单号：{}", confirmOrder.getId());
            return;
        }
        confirmOrder.setStatus(ConfirmOrderStatusEnum.PENDING.getCode());

        // 只读已认领的订单，不重新构造入站请求或重复校验验证码。
        var tickets = JSON.parseArray(confirmOrder.getTickets(), ConfirmOrderTicketReq.class);
        Date date = confirmOrder.getDate();
        String trainCode = confirmOrder.getTrainCode();
        DailyTrainTicket route = time("seat.route", () -> dailyTrainTicketService.selectByUnique(
                date, trainCode, confirmOrder.getStart(), confirmOrder.getEnd()));
        reduceTickets(tickets, route);

        var chosen = new ArrayList<DailyTrainSeat>(tickets.size());
        var first = tickets.get(0);
        String type = first.getSeatTypeCode();
        int from = route.getStartIndex(), to = route.getEndIndex();
        if (StrUtil.isNotBlank(first.getSeat())) {
            // 入口已校验同席别、两排内不重复。偏移以首位乘客为原点，可为负数。
            var columns = SeatColEnum.getColsByType(type);
            var layout = new ArrayList<String>();
            for (int row = 1; row <= 2; row++) {
                for (var col : columns) { layout.add(col.getCode() + row); }
            }
            int origin = layout.indexOf(first.getSeat());
            var offsets = tickets.stream().map(t -> layout.indexOf(t.getSeat()) - origin).toList();
            getSeat(chosen, date, trainCode, type, first.getSeat().substring(0, 1), offsets, from, to);
        } else {
            // 同席别一次按座序取前 N 座；混席仍按乘客顺序逐人排除已选 ID。
            int limit = tickets.size() > 1 && tickets.stream().allMatch(t -> type.equals(t.getSeatTypeCode()))
                    ? tickets.size() : 1;
            for (int i = 0; i < tickets.size(); i += limit) {
                String requested = tickets.get(i).getSeatTypeCode();
                var candidates = limit > 1 ? batchSeatReservation.selectAvailable(date, trainCode, requested, from, to, limit)
                        : time("seat.selection", () -> dailyTrainSeatService.selectFirstAvailable(
                                date, trainCode, requested, from, to, chosen.stream().map(DailyTrainSeat::getId).toList()));
                for (var seat : candidates) {
                    if (available(seat.getSell(), from, to)) { chosen.add(calSell(seat, from, to)); }
                }
            }
        }

        // 选座结果必须按乘客顺序全部命中；座位、区间库存和出票事件在同一事务中写入。
        if (chosen.size() != tickets.size()) {
            throw new BusinessException(BusinessExceptionEnum.CONFIRM_ORDER_TICKET_COUNT_ERROR);
        }
        try {
            afterConfirmOrderService.afterDoConfirm(route, chosen, tickets, confirmOrder);
        } catch (Exception e) {
            LOG.error("保存购票信息失败", e);
            BusinessException failure = new BusinessException(BusinessExceptionEnum.CONFIRM_ORDER_EXCEPTION);
            failure.initCause(e);
            throw failure;
        }
    }

    /** 指定布局必须在同一车厢一次选齐。 */
    private void getSeat(List<DailyTrainSeat> chosen, Date date, String trainCode, String seatType,
                         String column, List<Integer> offsets, Integer from, Integer to) {
        for (var carriage : dailyTrainCarriageService.selectBySeatType(date, trainCode, seatType)) {
            var seats = dailyTrainSeatService.selectByCarriage(date, trainCode, carriage.getIndex());
            // 先在原快照上只读检查，失败的组合不复制座位、不生成临时位图。
            candidate:
            for (int i = 0; i < seats.size(); i++) {
                if (!column.equals(seats.get(i).getCol())) { continue; }
                for (int j = 0; j < offsets.size(); j++) {
                    int at = i + offsets.get(j);
                    if (at < 0 || at >= seats.size() || !available(seats.get(at).getSell(), from, to)) {
                        continue candidate;
                    }
                }
                for (int offset : offsets) {
                    chosen.add(calSell(seats.get(i + offset).copy(), from, to));
                }
                return;
            }
        }
    }

    private static boolean available(String sell, int from, int to) {
        // 与原 substring 一样拒绝越界位图；终点站开始的下一段可由其他乘客占用。
        Objects.checkFromToIndex(from, to, sell.length());
        int occupied = sell.indexOf('1', from);
        return occupied < 0 || occupied >= to;
    }

    private static DailyTrainSeat calSell(DailyTrainSeat seat, int from, int to) {
        // 保留原值供数据库 CAS；仅覆盖已验证的半开区间，不限制线路位图长度。
        seat.setSellBeforeUpdate(seat.getSell());
        char[] updated = seat.getSell().toCharArray();
        Arrays.fill(updated, from, to, '1');
        seat.setSell(new String(updated));
        return seat;
    }

    private static void reduceTickets(List<ConfirmOrderTicketReq> tickets, DailyTrainTicket route) {
        // 同席别多人逐张预扣本次读取的快照，真正的库存扣减仍由事务校验。
        for (var ticket : tickets) {
            switch (SeatTypeEnum.getEnumByCode(ticket.getSeatTypeCode())) {
                case YDZ -> route.setYdz(decrement(route.getYdz()));
                case EDZ -> route.setEdz(decrement(route.getEdz()));
                case RW -> route.setRw(decrement(route.getRw()));
                case YW -> route.setYw(decrement(route.getYw()));
                case YZ -> route.setYz(decrement(route.getYz()));
            }
        }
    }

    private static int decrement(int stock) {
        if (stock <= 0) { throw new BusinessException(BusinessExceptionEnum.CONFIRM_ORDER_TICKET_COUNT_ERROR); }
        return stock - 1;
    }

    public void doConfirmBlock(ConfirmOrderDoReq req, BlockException e) {
        LOG.info("购票请求被限流：{}", req);
        throw new BusinessException(BusinessExceptionEnum.CONFIRM_ORDER_FLOW_EXCEPTION);
    }

    public Integer queryLineCount(Long id) {
        // 同一条语句核验归属并读队列快照，不传输乘客 JSON；他人订单与缺失订单不可区分。
        return jdbc.query("""
                SELECT o.status, CASE WHEN o.status='I' AND o.create_time IS NOT NULL THEN (
                    SELECT COUNT(*) FROM confirm_order q
                    WHERE q.`date`=o.`date` AND q.train_code=o.train_code
                      AND q.status IN ('I','P') AND q.create_time<o.create_time
                ) END AS ahead
                FROM confirm_order o WHERE o.id=? AND o.member_id=?
                """, rs -> {
            if (!rs.next()) { throw new IllegalArgumentException("订单不存在"); }
            return switch (EnumUtil.getBy(ConfirmOrderStatusEnum::getCode, rs.getString("status"))) {
                // 同毫秒提交互不计入；缺失提交时间的旧数据不能误报队首。
                case INIT -> Math.toIntExact(Objects.requireNonNull(rs.getObject("ahead", Long.class), "订单缺少入队时间"));
                case PENDING, ISSUING -> 0;
                case SUCCESS -> -1;
                case FAILURE -> -2;
                case EMPTY -> -3;
                case CANCEL -> -4;
            };
        }, id, com.wei.xin12306.common.context.LoginMemberContext.getId());
    }

    @org.springframework.transaction.annotation.Transactional
    public Integer cancel(Long id) {
        ConfirmOrderExample confirmOrderExample = new ConfirmOrderExample();
        ConfirmOrderExample.Criteria criteria = confirmOrderExample.createCriteria();
        criteria.andIdEqualTo(id).andMemberIdEqualTo(com.wei.xin12306.common.context.LoginMemberContext.getId())
                .andStatusEqualTo(ConfirmOrderStatusEnum.INIT.getCode());
        ConfirmOrder confirmOrder = new ConfirmOrder();
        confirmOrder.setStatus(ConfirmOrderStatusEnum.CANCEL.getCode());
        int changed = confirmOrderMapper.updateByExampleSelective(confirmOrder, confirmOrderExample);
        if (changed == 1) {
            // Only the winning I->C transition releases the reservation, including repeated cancel calls.
            skTokenService.refund(id);
        }
        return changed;
    }
}
