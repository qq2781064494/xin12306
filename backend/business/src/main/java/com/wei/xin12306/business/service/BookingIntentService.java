package com.wei.xin12306.business.service;

import cn.hutool.crypto.digest.DigestUtil;
import com.wei.xin12306.business.enums.RedisKeyPreEnum;
import com.wei.xin12306.business.feign.MemberFeign;
import com.wei.xin12306.business.req.ConfirmOrderDoReq;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.resp.CommonResp;
import jakarta.validation.constraints.*;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;

import static com.wei.xin12306.business.service.BookingLedger.*;

/** 会员一次明确确认对应一次受理。库存、额度、排队、出票与退款仍由原有票务事务负责。 */
@Service
public class BookingIntentService {
    private static final String OP = "[a-zA-Z0-9_-]{8,64}";
    private static final String ID = "[1-9][0-9]{0,18}";
    private static final SecureRandom RANDOM = new SecureRandom();
    private final BookingLedger ledger;
    private final BookingReceipt receipt;
    private final MemberFeign member;
    private final StringRedisTemplate redis;
    private final BeforeConfirmOrderService ordinary;
    private final ObjectProvider<QueuedAdmissionService> queue;
    private final ConfirmOrderService orders;
    private final boolean enabled;

    public BookingIntentService(BookingLedger ledger, BookingReceipt receipt, MemberFeign member,
                                StringRedisTemplate redis, BeforeConfirmOrderService ordinary,
                                ObjectProvider<QueuedAdmissionService> queue, ConfirmOrderService orders,
                                @Value("${orders.booking-intents.enabled:false}") boolean enabled) {
        this.ledger = ledger;
        this.receipt = receipt;
        this.member = member;
        this.redis = redis;
        this.ordinary = ordinary;
        this.queue = queue;
        this.orders = orders;
        this.enabled = enabled;
    }

    public record Prepare(@NotNull @Pattern(regexp = OP) String operationId,
                          @NotNull @Pattern(regexp = OP) String slotId,
                          @NotNull @Pattern(regexp = ID) String ticketId,
                          @NotNull @Pattern(regexp = "[0-9]{4}-[0-9]{2}-[0-9]{2}") String runDate,
                          @NotNull @Pattern(regexp = "[A-Z]?[0-9]{1,5}") String trainCode,
                          @NotBlank @Size(max = 20) String start, @NotBlank @Size(max = 20) String end,
                          @NotNull @Pattern(regexp = "[1-5]") String seatType,
                          @Min(1) @Max(100000000) long unitPriceCents,
                          @NotEmpty @Size(max = 5) List<@NotNull @Pattern(regexp = ID) String> passengerIds) { }
    public record Cancel(@NotNull @Pattern(regexp = OP) String operationId,
                         @NotNull @Pattern(regexp = ID) String orderId) { }
    public record Consent(@NotNull @Pattern(regexp = OP) String operationId, @Min(1) long version,
                          @NotNull @Pattern(regexp = OP) String imageCodeToken,
                          @NotNull @Pattern(regexp = "[A-Za-z0-9]{4}") String imageCode) {
        @Override public String toString() { return "Consent[redacted]"; }
    }
    public record Submission(@NotNull @Pattern(regexp = OP) String operationId, @Min(1) long version,
                             @NotNull @Pattern(regexp = "bcf_[A-Za-z0-9_-]{43}") String confirmationRef) {
        @Override public String toString() { return "Submission[redacted]"; }
    }
    public record Confirmation(String operationId, String intentId, long version, String confirmationRef,
                               String expiresAt) {
        @Override public String toString() { return "Confirmation[redacted]"; }
    }
    public record Status(String operationId, String intentId, String slotId, String operationType,
                         String businessState, String orderState, long version, String mode, String requestId,
                         String orderId, boolean operationTerminal, boolean orderTerminal, boolean safeToRebook,
                         boolean cancelEligible, String expiresAt, long unitPriceCents, long totalCents, String ticketId,
                         String runDate, String trainCode, String start, String end, String seatType, int quantity,
                         String departureDateTime, String arrivalDateTime) { }
    public record Review(Status status, List<String> passengerNames) {
        @Override public String toString() { return "Review[redacted]"; }
    }

    public Status prepare(long owner, String login, Prepare req) {
        requireEnabled();
        if (req.passengerIds().size() != new HashSet<>(req.passengerIds()).size()) {
            throw new IllegalArgumentException("乘客重复");
        }
        String digest = DigestUtil.sha256Hex(com.alibaba.fastjson.JSON.toJSONString(List.of(req.slotId(),
                req.ticketId(), req.runDate(), req.trainCode(), req.start(), req.end(), req.seatType(),
                req.unitPriceCents(), req.passengerIds().stream().sorted().toList())));
        Status old = ledger.existing(owner, req.operationId(), PURCHASE, digest);
        if (old != null) { return old; }
        ConfirmOrderDoReq order = order(owner, login, req);
        Body body = receipt.quote(req);
        long departure = OffsetDateTime.parse(body.departureDateTime()).toInstant().toEpochMilli();
        long deadline = Math.min(System.currentTimeMillis() + 180_000, departure);
        return ledger.open(owner, req.operationId(), PURCHASE, req.slotId(), digest, body,
                BeforeConfirmOrderService.requestHash(order), null, deadline);
    }

    public Status prepareCancel(long owner, Cancel req) {
        requireEnabled();
        String digest = DigestUtil.sha256Hex("cancel:" + req.orderId());
        Status old = ledger.existing(owner, req.operationId(), CANCEL, digest);
        if (old != null) { return old; }
        Row purchase = ledger.purchase(owner, req.orderId());
        if (!ledger.status(purchase).cancelEligible()) { throw new IllegalArgumentException("当前已不可取消排队"); }
        return ledger.open(owner, req.operationId(), CANCEL, req.orderId(), digest, purchase.body(),
                null, req.orderId(), System.currentTimeMillis() + 180_000);
    }

    public Status status(long owner, String operationId) {
        return ledger.status(ledger.load(owner, operationId));
    }

    public Review review(long owner, String login, String intent, String operationId) {
        Row row = ledger.load(owner, operationId);
        row.requireIntent(intent);
        var req = order(owner, login, row.body().purchase());
        if (PURCHASE.equals(row.kind()) && !row.requestHash().equals(BeforeConfirmOrderService.requestHash(req))) {
            throw new IllegalArgumentException("乘车人已变更，请重新准备意图");
        }
        return new Review(ledger.status(row), req.getTickets().stream()
                .map(ConfirmOrderTicketReq::getPassengerName).toList());
    }

    public Confirmation confirm(long owner, String intent, Consent consent) {
        requireEnabled();
        return ledger.locked(owner, consent.operationId(), row -> {
            row.requireIntent(intent);
            long now = System.currentTimeMillis();
            if (!row.prepared() || row.revision() != consent.version() || row.expires() <= now) {
                throw new IllegalArgumentException("意图已失效，请核对原操作");
            }
            BeforeConfirmOrderService.validateCaptchaToken(consent.imageCodeToken());
            ordinary.consumeCaptcha(consent.imageCodeToken(), consent.imageCode());
            byte[] bytes = new byte[32];
            RANDOM.nextBytes(bytes);
            String proof = "bcf_" + Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
            long until = Math.min(row.expires(), now + 90_000);
            String hash = DigestUtil.sha256Hex(proof);
            if (PURCHASE.equals(row.kind())) {
                // 只在本人验码成功后生成受理交接键。旧网页不能写入此命名空间或直接消费它。
                redis.opsForValue().set(handoffKey(hash), handoffValue(proof), Duration.ofMillis(until - now));
            }
            ledger.confirm(row, hash, until);
            return new Confirmation(row.operation(), intent, row.revision() + 1, proof, Instant.ofEpochMilli(until).toString());
        });
    }

    public Status submit(long owner, String login, String intent, Submission request) {
        Row row = ledger.load(owner, request.operationId());
        row.requireIntent(intent);
        requireKind(row, PURCHASE);
        if (!row.prepared()) { return ledger.status(row); }
        requireEnabled();
        verify(row, request);

        // 所有远端会员查询和报价验证都在锁外，最终准入时再次校验当前版本及确认有效期。
        Prepare req = row.body().purchase();
        var order = order(owner, login, req);
        if (!row.requestHash().equals(BeforeConfirmOrderService.requestHash(order)) || !receipt.quote(req).equals(row.body())) {
            throw new IllegalArgumentException("乘客或行程已变更，请重新确认");
        }
        order.setImageCodeToken(handoffKey(row.proofHash()));
        order.setImageCode(handoffValue(request.confirmationRef()));
        QueuedAdmissionService queued = queue.getIfAvailable();
        String requestId = DigestUtil.sha256Hex((queued == null ? "" : owner + ":") + order.getImageCodeToken());
        boolean won = ledger.locked(owner, row.operation(), current -> {
            if (!current.prepared()) { return false; }
            verify(current, request);
            ledger.claim(current, queued == null ? "ORDINARY" : "QUEUED", requestId);
            return true;
        });
        if (won) {
            try {
                if (queued == null) {
                    ordinary.acceptBooking(order, owner, row.operation());
                } else {
                    // 返回 202 只说明 Broker 收到了消息。满足 CAS 条件才记回调，不能覆盖消费终态。
                    queued.enqueueBooking(order, owner, row.operation()).setResultHandler(
                            result -> acknowledge(intent, requestId, result));
                }
            } catch (IllegalArgumentException invalid) {
                // 普通模式已回滚。队列发布期间的异常可能晚于投递，必须保留原号等待消费回执。
                if (queued == null) { ledger.acknowledge(intent, "REJECTED"); }
            } catch (BusinessException exhausted) {
                if (exhausted.getE() != BusinessExceptionEnum.CONFIRM_ORDER_SK_TOKEN_FAIL) { throw exhausted; }
                // 抢票额度不等于区间席位库存。原事务已回滚，不能据此断言该席别售罄。
                ledger.acknowledge(intent, "ADMISSION_BUSY");
            }
        }
        return status(owner, row.operation());
    }

    private void acknowledge(String intent, String requestId, Object result) {
        if (result instanceof ResponseEntity<?> http && http.getBody() instanceof CommonResp<?> body
                && body.getContent() instanceof QueuedAdmissionService.Status ack && requestId.equals(ack.requestId())) {
            switch (ack.status()) {
                case "QUEUED" -> ledger.acknowledge(intent, "QUEUED");
                case "SOLD_OUT" -> ledger.acknowledge(intent, "NO_STOCK");
                case "ADMISSION_BUSY" -> ledger.acknowledge(intent, "ADMISSION_BUSY");
                default -> { /* 未获可靠回执，保留 RECONCILING，不切换到普通模式。 */ }
            }
        }
    }

    public Status cancel(long owner, String intent, Submission request) {
        return ledger.locked(owner, request.operationId(), row -> {
            row.requireIntent(intent);
            requireKind(row, CANCEL);
            if (!row.prepared()) { return ledger.status(row); }
            requireEnabled();
            verify(row, request);
            ledger.claim(row, CANCEL, null);
            // 原 cancel 用当前会员和 I 状态做条件更新；退款与取消结果在同一事务，失败一起回滚。
            boolean canceled = orders.cancel(Long.valueOf(row.orderId())) == 1;
            ledger.acknowledge(intent, canceled ? "CANCELED" : "CANCEL_DENIED");
            return status(owner, request.operationId());
        });
    }

    private ConfirmOrderDoReq order(long owner, String login, Prepare req) {
        var passengers = member.myPassengers(login);
        if (passengers == null || !passengers.isSuccess() || passengers.getContent() == null) {
            throw new IllegalStateException("暂不可验证乘车人");
        }
        var tickets = new ArrayList<ConfirmOrderTicketReq>();
        for (String id : req.passengerIds().stream().sorted().toList()) {
            var own = passengers.getContent().stream()
                    .filter(p -> id.equals(p.id()) && Long.toString(owner).equals(p.memberId())).findFirst()
                    .orElseThrow(() -> new IllegalArgumentException("乘客不属于当前会员"));
            var ticket = new ConfirmOrderTicketReq();
            ticket.setPassengerId(Long.valueOf(id));
            ticket.setSeatTypeCode(req.seatType());
            ticket.setPassengerName(own.name());
            ticket.setPassengerType(own.type());
            tickets.add(ticket);
        }
        var order = new ConfirmOrderDoReq();
        order.setTrainCode(req.trainCode());
        order.setStart(req.start());
        order.setEnd(req.end());
        order.setDailyTrainTicketId(Long.valueOf(req.ticketId()));
        order.setDate(TimetableTime.date(LocalDate.parse(req.runDate())));
        order.setTickets(tickets);
        return order;
    }

    private static void requireKind(Row row, String kind) {
        if (!row.kind().equals(kind)) { throw new IllegalArgumentException("意图用途不一致"); }
    }

    private static void verify(Row row, Submission request) {
        long now = System.currentTimeMillis();
        if (!CONFIRMED.equals(row.state()) || row.revision() != request.version() || now >= row.expires()
                || now >= row.proofUntil() || !MessageDigest.isEqual(row.proofHash().getBytes(StandardCharsets.UTF_8),
                DigestUtil.sha256Hex(request.confirmationRef()).getBytes(StandardCharsets.UTF_8))) {
            throw new IllegalArgumentException("确认无效或已过期");
        }
    }

    private void requireEnabled() {
        if (!enabled) { throw new IllegalArgumentException("当前未开放意图写入"); }
    }

    private static String handoffKey(String hash) {
        return RedisKeyPreEnum.BOOKING_HANDOFF.getCode() + hash;
    }

    private static String handoffValue(String proof) {
        return DigestUtil.sha256Hex("verified:" + proof);
    }
}
