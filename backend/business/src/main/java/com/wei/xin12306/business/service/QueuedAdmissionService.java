package com.wei.xin12306.business.service;

import cn.hutool.crypto.digest.DigestUtil;
import cn.hutool.core.date.DateUtil;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.business.req.ConfirmOrderDoReq;
import com.wei.xin12306.common.resp.CommonResp;
import jakarta.annotation.Resource;
import jakarta.servlet.http.HttpServletRequest;
import jdk.jfr.Event;
import jdk.jfr.Name;
import jdk.jfr.StackTrace;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.apache.rocketmq.client.producer.SendCallback;
import org.apache.rocketmq.client.producer.SendResult;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.apache.rocketmq.spring.support.RocketMQHeaders;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.core.io.ClassPathResource;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.messaging.support.MessageBuilder;
import org.springframework.stereotype.Service;
import org.springframework.web.context.request.async.DeferredResult;

import java.util.List;
import java.util.concurrent.Semaphore;
import java.util.concurrent.atomic.AtomicBoolean;

@Service
@ConditionalOnProperty(name = "orders.queue.enabled", havingValue = "true")
public class QueuedAdmissionService {
    private static final Logger LOG = LoggerFactory.getLogger(QueuedAdmissionService.class);
    private static final DefaultRedisScript<Long> CLAIM_CAPTCHA = new DefaultRedisScript<>();
    static {
        CLAIM_CAPTCHA.setLocation(new ClassPathResource("redis/admission-gate.lua"));
        CLAIM_CAPTCHA.setResultType(Long.class);
    }

    @Resource private StringRedisTemplate redis;
    @Resource private RocketMQTemplate mq;
    @Resource private ObjectMapper mapper;
    @Resource private JdbcTemplate jdbc;
    @Resource private RedisAdmissionPermits permits;
    @Value("${orders.queue.topic:XIN_ORDER_REQUESTS}") private String topic;
    @Value("${orders.queue.permit-timeout-ms:15000}") private long permitTimeoutMillis;
    private final Semaphore pendingSends;

    public QueuedAdmissionService(@Value("${orders.queue.max-pending-sends:2048}") int maxPendingSends) {
        if (maxPendingSends < 1) { throw new IllegalArgumentException("orders.queue.max-pending-sends must be positive"); }
        pendingSends = new Semaphore(maxPendingSends);
    }

    public DeferredResult<ResponseEntity<CommonResp<Status>>> enqueue(ConfirmOrderDoReq req, long memberId,
                                                                       HttpServletRequest request) {
        BeforeConfirmOrderService.validateOrderShape(req);
        BeforeConfirmOrderService.validateCaptchaToken(req.getImageCodeToken());
        return publish(req, memberId, request, null);
    }

    DeferredResult<ResponseEntity<CommonResp<Status>>> enqueueBooking(ConfirmOrderDoReq req, long memberId,
                                                                      String operationId) {
        BeforeConfirmOrderService.validateOrderShape(req);
        BookingReceipt.requireHandoff(req, operationId);
        return publish(req, memberId, null, operationId);
    }

    private DeferredResult<ResponseEntity<CommonResp<Status>>> publish(ConfirmOrderDoReq req, long memberId,
                                                                      HttpServletRequest request, String operationId) {
        String requestId = DigestUtil.sha256Hex(memberId + ":" + req.getImageCodeToken());
        if (request != null) { request.setAttribute("queuedRequestId", requestId); }
        trace(requestId, "request.enter");
        var response = new DeferredResult<ResponseEntity<CommonResp<Status>>>(5_000L);
        response.onTimeout(() -> complete(response, requestId, "response.timeout", unavailable(requestId)));
        response.onError(error -> trace(requestId, "response.io_error"));
        response.onCompletion(() -> trace(requestId, "response.async_complete"));
        if (!pendingSends.tryAcquire()) {
            complete(response, requestId, "publisher.saturated", unavailable(requestId));
            return response;
        }
        // Hold an upper bound on broker requests, including requests whose HTTP clients disconnect.
        var released = new AtomicBoolean();
        Runnable release = () -> {
            if (released.compareAndSet(false, true)) { pendingSends.release(); }
        };
        try {
            String binding = "queued:" + requestId + ":" + BeforeConfirmOrderService.requestHash(req);
            String captcha = req.getImageCodeToken();
            Long claimed = claim(req, binding, requestId, memberId);
            if (Long.valueOf(8).equals(claimed)) {
                release.run();
                complete(response, requestId, "inventory.permit_unavailable", unavailable(requestId));
                return response;
            }
            if (Long.valueOf(3).equals(claimed) || Long.valueOf(4).equals(claimed)) {
                release.run();
                boolean soldOut = Long.valueOf(4).equals(claimed);
                String message = soldOut ? "该区间席别已售罄" : "该区间的购票名额正在处理，请稍后重试";
                complete(response, requestId, "inventory.admission_busy", ResponseEntity.status(409).body(
                        new CommonResp<>(false, "409", message, new Status(requestId,
                                soldOut ? "SOLD_OUT" : "ADMISSION_BUSY", null, message))));
                return response;
            }
            boolean withPermit = Long.valueOf(6).equals(claimed);
            boolean permitRetry = Long.valueOf(5).equals(claimed);
            if (Long.valueOf(7).equals(claimed)) {
                release.run();
                complete(response, requestId, "receipt.replay", queued(requestId));
                return response;
            }
            if (!Long.valueOf(1).equals(claimed) && !Long.valueOf(2).equals(claimed) && !withPermit && !permitRetry) {
                throw new IllegalArgumentException("验证码不正确、已过期或已用于其他请求");
            }
            trace(requestId, "captcha.bound");
            // The Redis binding proves the original payload. A committed receipt makes an HTTP retry safe to confirm locally.
            if ((Long.valueOf(2).equals(claimed) || permitRetry)
                    && !"PENDING_OR_UNKNOWN".equals(status(requestId, memberId).status())) {
                release.run();
                complete(response, requestId, "receipt.replay", queued(requestId));
                return response;
            }
            if (permitRetry) {
                // A send can be in flight even when its HTTP caller disconnected.
                release.run();
                complete(response, requestId, "publisher.pending_replay", unavailable(requestId));
                return response;
            }
            // The trusted producer vouches for the captcha. Keep its answer and token out of the broker log.
            req.setImageCode(null);
            req.setImageCodeToken(null);
            String body = mapper.writeValueAsString(new Command(requestId, memberId, req, operationId));
            trace(requestId, "publisher.submit");
            // Map the same preferred quota shard to the same broker queue. Pull batches
            // then tend to debit disjoint shard sets across queues. DB constraints still protect retries.
            mq.asyncSendOrderly(topic, MessageBuilder.withPayload(body).setHeader(RocketMQHeaders.KEYS, requestId).build(),
                    shardRoutingKey(requestId),
                    new SendCallback() {
                        @Override
                        public void onSuccess(SendResult result) {
                            release.run();
                            // A disk/replica timeout is ambiguous. The client retries with the same request ID.
                            boolean confirmed = result.getSendStatus() == SendStatus.SEND_OK;
                            if (confirmed && withPermit) {
                                try {
                                    permits.markSent(captcha, binding);
                                } catch (RuntimeException redisFailure) {
                                    LOG.warn("Could not cache broker acknowledgment for {}", requestId, redisFailure);
                                }
                            }
                            complete(response, requestId, confirmed ? "broker.send_ok" : "broker.unconfirmed",
                                    confirmed ? queued(requestId) : unavailable(requestId));
                        }

                        @Override
                        public void onException(Throwable error) {
                            release.run();
                            complete(response, requestId, "broker.send_error", unavailable(requestId));
                        }
                    }, 3_000L);
        } catch (IllegalArgumentException invalid) {
            release.run();
            throw invalid;
        } catch (RuntimeException | JsonProcessingException error) {
            release.run();
            complete(response, requestId, "publisher.error", unavailable(requestId));
        }
        return response;
    }

    private Long claim(ConfirmOrderDoReq req, String binding, String requestId, long memberId) {
        // A pool is opt-in per itinerary and seat class. Unprovisioned routes and group bookings use the normal path.
        List<String> keys = req.getTickets().size() == 1
                ? List.of(req.getImageCodeToken(), RedisAdmissionPermits.pool(req.getDailyTrainTicketId(),
                        DateUtil.formatDate(req.getDate()), req.getTrainCode(), req.getStart(), req.getEnd(),
                        req.getTickets().get(0).getSeatTypeCode()), RedisAdmissionPermits.LEASES, RedisAdmissionPermits.DUE,
                        RedisAdmissionPermits.request(requestId))
                : List.of(req.getImageCodeToken());
        return redis.execute(CLAIM_CAPTCHA, keys, req.getImageCode(), binding, requestId,
                Long.toString(memberId), Long.toString(permitTimeoutMillis));
    }

    static String shardRoutingKey(String requestId) {
        // RocketMQ hashes this key to select a queue. Sequential one-character keys distribute evenly.
        return Character.toString('A' + SkTokenService.preferredShard(requestId));
    }

    private static void complete(DeferredResult<ResponseEntity<CommonResp<Status>>> response, String requestId,
                                 String phase, ResponseEntity<CommonResp<Status>> result) {
        trace(requestId, phase);
        // MVC can expire the request before RocketMQ calls back. Track which result won independently of socket delivery.
        trace(requestId, response.setResult(result) ? "response.result_set" : "response.result_ignored");
    }

    private static ResponseEntity<CommonResp<Status>> queued(String requestId) {
        return ResponseEntity.accepted().body(new CommonResp<>(new Status(requestId, "QUEUED", null, null)));
    }

    private static void trace(String requestId, String phase) {
        var event = new HttpConfirmation();
        if (event.isEnabled()) {
            event.requestId = requestId;
            event.phase = phase;
            event.commit();
        }
    }

    /** Optional per-request tracing records the opaque request ID and phase only. */
    @Name("xin.OrderHttpConfirmation")
    @StackTrace(false)
    static final class HttpConfirmation extends Event {
        String requestId;
        String phase;
    }

    public Status status(String requestId, long memberId) {
        if (!requestId.matches("[0-9a-f]{64}")) { throw new IllegalArgumentException("请求 ID 无效"); }
        return jdbc.query("SELECT status,order_id,message FROM queued_order_request WHERE request_id=? AND member_id=?",
                rs -> rs.next() ? new Status(requestId, rs.getString(1), rs.getString(2), rs.getString(3))
                        : new Status(requestId, "PENDING_OR_UNKNOWN", null, null), requestId, memberId);
    }

    private static ResponseEntity<CommonResp<Status>> unavailable(String requestId) {
        return ResponseEntity.status(503).body(new CommonResp<>(false, "503", "暂未确认入队，请保留原请求重试",
                new Status(requestId, "UNCONFIRMED", null, null)));
    }

    /** 旧网页及历史消息没有 operationId，仍然走原受理路径。 */
    public record Command(String requestId, long memberId, ConfirmOrderDoReq order, String operationId) {
        public Command(String requestId, long memberId, ConfirmOrderDoReq order) {
            this(requestId, memberId, order, null);
        }
    }
    public record Status(String requestId, String status, String orderId, String message) { }
}
