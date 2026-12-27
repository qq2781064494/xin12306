package com.wei.xin12306.business.service;

import cn.hutool.core.date.DateTime;
import cn.hutool.crypto.digest.DigestUtil;
import com.alibaba.csp.sentinel.annotation.SentinelResource;
import com.alibaba.csp.sentinel.slots.block.BlockException;
import com.alibaba.fastjson.JSON;
import com.alibaba.fastjson.JSONObject;
import com.wei.xin12306.business.domain.ConfirmOrder;
import com.wei.xin12306.business.enums.ConfirmOrderStatusEnum;
import com.wei.xin12306.business.enums.RedisKeyPreEnum;
import com.wei.xin12306.business.enums.SeatColEnum;
import com.wei.xin12306.business.feign.MemberFeign;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import com.wei.xin12306.business.req.ConfirmOrderDoReq;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.req.PassengerOwnershipReq;
import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.util.SnowUtil;
import feign.FeignException;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.sql.SQLException;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static com.wei.xin12306.business.config.AdmissionProfile.time;
import static com.wei.xin12306.business.config.AdmissionProfile.trackCommit;

@Service
public class BeforeConfirmOrderService {

    private static final Logger LOG = LoggerFactory.getLogger(BeforeConfirmOrderService.class);
    private static final Set<String> SEAT_TYPES = Set.of("1", "2", "3", "4", "5");
    private static final DefaultRedisScript<Long> CONSUME_CAPTCHA = new DefaultRedisScript<>(
            "local v=redis.call('get',KEYS[1]); if v and string.lower(v)==string.lower(ARGV[1]) "
                    + "then return redis.call('del',KEYS[1]) else return 0 end", Long.class);

    @Resource
    private ConfirmOrderMapper confirmOrderMapper;

    @Resource
    private SkTokenService skTokenService;

    @Resource private JdbcTemplate jdbc;
    @Resource private MemberFeign member;
    @Resource private BookingReceipt bookings;
    @Resource private StringRedisTemplate redis;
    private final TransactionTemplate orderTx;

    public BeforeConfirmOrderService(PlatformTransactionManager transactionManager) {
        orderTx = new TransactionTemplate(transactionManager);
        // Each attempt owns its transaction. A depleted preferred shard is retried after rollback.
        orderTx.setIsolationLevel(org.springframework.transaction.TransactionDefinition.ISOLATION_READ_COMMITTED);
    }

    /** Bind the idempotency key to business input, excluding presentation-only captcha/log fields. */
    static String requestHash(ConfirmOrderDoReq req) {
        return DigestUtil.sha256Hex(JSON.toJSONString(List.of(
                req.getDate().getTime(), req.getTrainCode(), req.getStart(), req.getEnd(),
                req.getDailyTrainTicketId(), req.getTickets())));
    }

    @SentinelResource(value = "beforeDoConfirm", blockHandler = "beforeDoConfirmBlock")
    public Long beforeDoConfirm(ConfirmOrderDoReq req) {
        validateOrderShape(req);
        validateCaptchaToken(req.getImageCodeToken());
        return acceptOrder(req, LoginMemberContext.getId(), null);
    }

    /** 只允许票务确认服务转交短时凭据；仍走原子验码、额度和受理事务。 */
    Long acceptBooking(ConfirmOrderDoReq req, long memberId, String operationId) {
        validateOrderShape(req);
        BookingReceipt.requireHandoff(req, operationId);
        return acceptOrder(req, memberId, operationId);
    }

    void consumeCaptcha(String token, String code) {
        Long captchaValid = time("redis.captcha", () -> redis.execute(CONSUME_CAPTCHA, List.of(token), code));
        if (!Long.valueOf(1).equals(captchaValid)) { throw new IllegalArgumentException("验证码不正确或已过期"); }
    }

    static void validateCaptchaToken(String token) {
        // Inventory hints are internal Redis keys, not user challenges.
        if (RedisKeyPreEnum.isInternalAdmissionKey(token)) {
            throw new IllegalArgumentException("验证码参数非法");
        }
    }

    static void validateOrderShape(ConfirmOrderDoReq req) {
        if (req.getLineNumber() != 0 || req.getTickets() == null || req.getTickets().isEmpty() || req.getTickets().size() > 5) {
            throw new IllegalArgumentException("一次请求只能提交一个订单，乘客数量为1至5人");
        }
    }

    boolean currentQuote(long memberId, String operationId) {
        return operationId == null || bookings.matches(memberId, operationId);
    }

    private Long acceptOrder(ConfirmOrderDoReq req, long memberId, String operationId) {
        String requestKey = DigestUtil.sha256Hex(req.getImageCodeToken());
        String fingerprint = requestHash(req);

        // Passenger validation may wait for Member. Do it before borrowing a business DB connection.
        try {
            time("member.validation", () -> validatePassengers(req.getTickets(), memberId));
        } catch (IllegalArgumentException | FeignException validationFailure) {
            // A committed replay remains valid even if the passenger was removed or Member is unavailable.
            Long existing = findAcceptedOrder(memberId, requestKey, fingerprint);
            if (existing != null) { return existing; }
            throw validationFailure;
        }

        long orderId = SnowUtil.getSnowflakeNextId();
        var event = new JSONObject();
        event.put("date", req.getDate());
        event.put("trainCode", req.getTrainCode());
        event.put("logId", MDC.get("LOG_ID"));
        event.put("requestHash", fingerprint);
        String payload = event.toJSONString();
        String tickets = JSON.toJSONString(req.getTickets());
        try {
            try {
                submit(req, memberId, requestKey, orderId, payload, tickets, false, operationId);
            } catch (PreferredShardDepleted depleted) {
                // The captcha was consumed by this invocation. Keep that proof in memory for this one retry.
                // The first transaction has rolled back, including any locks taken by the failed UPDATE.
                submit(req, memberId, requestKey, orderId, payload, tickets, true, operationId);
            }
            return orderId;
        } catch (DataIntegrityViolationException failure) {
            // This Spring/JDBC combination can translate MySQL's duplicate-key error to the broader parent type.
            if (!(failure.getMostSpecificCause() instanceof SQLException sqlError) || sqlError.getErrorCode() != 1062) {
                throw failure;
            }
            // Read the winner after rollback, so concurrent duplicates never consume the captcha or debit twice.
            Long existing = findAcceptedOrder(memberId, requestKey, fingerprint);
            if (existing != null) { return existing; }
            throw failure;
        } catch (InvalidInterval failure) {
            // A committed replay still returns its order even if the itinerary was later changed.
            Long existing = findAcceptedOrder(memberId, requestKey, fingerprint);
            if (existing != null) { return existing; }
            throw failure;
        }
    }

    /** Only the trusted queue consumer calls this after the ingress has bound the captcha to the request. */
    public void acceptQueued(ConfirmOrderDoReq req, long memberId, String requestId) {
        acceptQueued(req, memberId, requestId, null);
    }

    void acceptQueued(ConfirmOrderDoReq req, long memberId, String requestId, String operationId) {
        String rejection = null;
        try {
            time("queued.member.validation", () -> validatePassengers(req.getTickets(), memberId));
        } catch (IllegalArgumentException rejected) {
            rejection = rejected.getMessage();
        }
        String rejectedReason = rejection;
        long orderId = SnowUtil.getSnowflakeNextId();
        var event = new JSONObject();
        event.put("date", req.getDate());
        event.put("trainCode", req.getTrainCode());
        event.put("requestHash", requestHash(req));
        String payload = event.toJSONString();
        String tickets = JSON.toJSONString(req.getTickets());

        try {
            try {
                persistQueued(req, memberId, requestId, orderId, payload, tickets, rejectedReason, false, operationId);
            } catch (PreferredShardDepleted depleted) {
                // Restart the transaction before the ordered multi-shard lock.
                persistQueued(req, memberId, requestId, orderId, payload, tickets, rejectedReason, true, operationId);
            }
        } catch (DataIntegrityViolationException failure) {
            // An idempotency conflict rolls back every provisional write. Only a committed receipt can ack a replay.
            if (!(failure.getMostSpecificCause() instanceof SQLException sqlError) || sqlError.getErrorCode() != 1062
                    || !Boolean.TRUE.equals(jdbc.queryForObject("SELECT EXISTS(SELECT 1 FROM queued_order_request "
                    + "WHERE request_id=? AND member_id=? AND completed_at IS NOT NULL)", Boolean.class, requestId, memberId))) {
                throw failure;
            }
        }
    }

    private void persistQueued(ConfirmOrderDoReq req, long memberId, String requestId, long orderId,
                               String payload, String tickets, String rejectedReason, boolean borrowFromShards,
                               String operationId) {
        time("queued.transaction", () -> orderTx.executeWithoutResult(transaction -> {
            String reason = rejectedReason;
            if (reason == null && !currentQuote(memberId, operationId)) { reason = "报价或行程已变更"; }
            if (reason == null) {
                try {
                    persistOrder(req, memberId, requestId, orderId, payload, tickets, borrowFromShards, true);
                } catch (InvalidInterval invalid) {
                    // INSERT ... SELECT inserted no row for an invalid interval.
                    reason = invalid.getMessage();
                } catch (BusinessException exhausted) {
                    if (exhausted.getE() != BusinessExceptionEnum.CONFIRM_ORDER_SK_TOKEN_FAIL) { throw exhausted; }
                    // Exhaustion is returned before any debit. Drop its provisional wakeup in the same transaction.
                    jdbc.update("DELETE FROM order_acceptance WHERE order_id=?", orderId);
                    reason = exhausted.getE().getDesc();
                }
            }
            // Insert the public outcome once, at the end of the same transaction as the debit and Outbox.
            jdbc.update("INSERT INTO queued_order_request(request_id,member_id,status,order_id,message,completed_at) VALUES(?,?,?,?,?,NOW(3))",
                    requestId, memberId, reason == null ? "ACCEPTED" : "REJECTED", reason == null ? orderId : null, reason);
            BookingReceipt.link(jdbc, operationId, memberId, requestId, req, "QUEUED", reason == null ? orderId : null);
        }));
    }

    private void submit(ConfirmOrderDoReq req, long memberId, String requestKey, long orderId, String payload,
                        String tickets, boolean borrowFromShards, String operationId) {
        time("transaction.total", () -> orderTx.executeWithoutResult(status -> {
            trackCommit();
            if (!currentQuote(memberId, operationId)) { throw new IllegalArgumentException("报价或行程已变更"); }
            time("transaction.body", () -> persistOrder(req, memberId, requestKey, orderId, payload, tickets, borrowFromShards, false));
            BookingReceipt.link(jdbc, operationId, memberId, requestKey, req, "ORDINARY", orderId);
        }));
    }

    private Long findAcceptedOrder(long memberId, String requestKey, String fingerprint) {
        return jdbc.query("SELECT order_id,payload FROM order_acceptance WHERE member_id=? AND request_key=?", rs -> {
            if (!rs.next()) { return null; }
            var event = JSON.parseObject(rs.getString("payload"));
            if (!fingerprint.equals(event.getString("requestHash"))) {
                throw new IllegalArgumentException("同一请求标识不能更改购票内容");
            }
            return rs.getLong("order_id");
        }, memberId, requestKey);
    }

    private void validatePassengers(List<ConfirmOrderTicketReq> tickets, long memberId) {
        PassengerOwnershipReq request = passengerOwnership(tickets, memberId);
        CommonResp<Object> ownership;
        try {
            ownership = member.validatePassengers(request);
        } catch (FeignException.BadRequest rejected) {
            throw new IllegalArgumentException("乘客不属于当前会员");
        }
        if (ownership == null || !ownership.isSuccess()) { throw new IllegalArgumentException("乘客不属于当前会员"); }
    }

    /** Validate each order's seat selection before sending passenger IDs to Member. */
    static PassengerOwnershipReq passengerOwnership(List<ConfirmOrderTicketReq> tickets, long memberId) {
        Set<Long> passengers = new HashSet<>();
        Set<String> selected = new HashSet<>();
        boolean hasSeat = tickets.stream().anyMatch(t -> t.getSeat() != null && !t.getSeat().isBlank());
        for (ConfirmOrderTicketReq ticket : tickets) {
            if (ticket.getPassengerId() == null || !passengers.add(ticket.getPassengerId()) || !SEAT_TYPES.contains(ticket.getSeatTypeCode())) {
                throw new IllegalArgumentException("乘客重复或席别非法");
            }
            if (hasSeat && (ticket.getSeat() == null || !ticket.getSeat().matches("[A-F][12]") || !selected.add(ticket.getSeat()) ||
                    !tickets.get(0).getSeatTypeCode().equals(ticket.getSeatTypeCode()) ||
                    SeatColEnum.getColsByType(ticket.getSeatTypeCode()).stream().noneMatch(c -> ticket.getSeat().startsWith(c.getCode())))) {
                throw new IllegalArgumentException("选座组合非法");
            }
        }
        return new PassengerOwnershipReq(memberId, new ArrayList<>(passengers));
    }

    private void persistOrder(ConfirmOrderDoReq req, long memberId, String requestKey, long orderId, String payload,
                              String tickets, boolean borrowFromShards, boolean queued) {
        // Check the itinerary and claim the unique request key in one JDBC round trip.
        int inserted = time("sql.acceptance", () -> jdbc.update("""
                INSERT INTO order_acceptance(order_id,member_id,request_key,payload)
                SELECT ?,?,?,? FROM daily_train_ticket
                WHERE id=? AND date=? AND train_code=? AND `start`=? AND `end`=? AND start_index<end_index
                """, orderId, memberId, requestKey, payload, req.getDailyTrainTicketId(), req.getDate(),
                req.getTrainCode(), req.getStart(), req.getEnd()));
        if (inserted != 1) { throw new InvalidInterval(); }

        // Consume the captcha after claiming the key, but before locking the hot admission-budget row.
        if (!borrowFromShards && !queued) {
            consumeCaptcha(req.getImageCodeToken(), req.getImageCode());
        }
        int quantity = req.getTickets().size();
        String shares = time("sql.quota", () -> borrowFromShards
                ? skTokenService.reserveFromAvailableShards(req.getDate(), req.getTrainCode(), quantity)
                : skTokenService.reservePreferred(req.getDate(), req.getTrainCode(), requestKey, quantity));
        if (shares == null) {
            if (!borrowFromShards) { throw new PreferredShardDepleted(); }
            throw new BusinessException(BusinessExceptionEnum.CONFIRM_ORDER_SK_TOKEN_FAIL);
        }

        // Commit the order, token debit and durable MQ event together.
        DateTime now = DateTime.now();
        ConfirmOrder order = new ConfirmOrder();
        order.setId(orderId);
        order.setCreateTime(now);
        order.setUpdateTime(now);
        order.setMemberId(memberId);
        order.setDate(req.getDate());
        order.setTrainCode(req.getTrainCode());
        order.setStart(req.getStart());
        order.setEnd(req.getEnd());
        order.setDailyTrainTicketId(req.getDailyTrainTicketId());
        order.setStatus(ConfirmOrderStatusEnum.INIT.getCode());
        order.setTickets(tickets);
        order.setAdmissionShares(shares);
        time("sql.order", () -> confirmOrderMapper.insert(order));
    }

    private static final class PreferredShardDepleted extends RuntimeException {
        private PreferredShardDepleted() {
            super(null, null, false, false);
        }
    }

    private static final class InvalidInterval extends IllegalArgumentException {
        private InvalidInterval() {
            super("车次或区间参数不一致");
        }
    }

    /**
     * 降级方法，需包含限流方法的所有参数和BlockException参数
     * @param req
     * @param e
     */
    public Long beforeDoConfirmBlock(ConfirmOrderDoReq req, BlockException e) {
        LOG.info("购票请求被限流：{}", req);
        throw new BusinessException(BusinessExceptionEnum.CONFIRM_ORDER_FLOW_EXCEPTION);
    }
}
