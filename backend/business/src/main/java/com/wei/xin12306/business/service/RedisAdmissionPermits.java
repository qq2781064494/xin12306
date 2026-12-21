package com.wei.xin12306.business.service;

import cn.hutool.crypto.digest.DigestUtil;
import com.wei.xin12306.business.enums.RedisKeyPreEnum;
import jakarta.annotation.Resource;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.core.io.ClassPathResource;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.util.Collections;
import java.util.HashMap;
import java.util.List;

@Service
@ConditionalOnProperty(name = "orders.queue.enabled", havingValue = "true")
class RedisAdmissionPermits {
    private static final String PREFIX = RedisKeyPreEnum.ADMISSION_PERMIT.getCode();
    static final String LEASES = PREFIX + "leases";
    static final String DUE = PREFIX + "due";
    private static final DefaultRedisScript<Long> SETTLE = new DefaultRedisScript<>();
    static {
        SETTLE.setLocation(new ClassPathResource("redis/admission-settle.lua"));
        SETTLE.setResultType(Long.class);
    }
    private static final DefaultRedisScript<Long> MARK_SENT = new DefaultRedisScript<>("""
            if redis.call('GET', KEYS[1]) ~= 'permit:' .. ARGV[1] then return 0 end
            local ttl = redis.call('PTTL', KEYS[1])
            if ttl <= 0 then return 0 end
            redis.call('PSETEX', KEYS[1], ttl, 'sent:' .. ARGV[1])
            return 1
            """, Long.class);

    @Resource private StringRedisTemplate redis;
    @Resource private JdbcTemplate jdbc;

    static String pool(long ticketId, String date, String train, String start, String end, String seatType) {
        // Bind the gate to the actual inventory row and itinerary, rather than trusting a submitted ID alone.
        return PREFIX + "stock:" + ticketId + ":" + seatType + ":"
                + DigestUtil.sha256Hex(String.join("\n", date, train, start, end));
    }

    static String request(String requestId) {
        return PREFIX + "request:" + requestId;
    }

    void markSent(String captcha, String binding) {
        redis.execute(MARK_SENT, List.of(captcha), binding);
    }

    @Scheduled(fixedDelayString = "${orders.queue.permit-recovery-ms:200}")
    void reconcile() {
        long now = System.currentTimeMillis();
        var due = redis.opsForZSet().rangeByScore(DUE, 0, now, 0, 64);
        if (due == null || due.isEmpty()) { return; }
        var ids = List.copyOf(due);
        var leases = redis.opsForHash().multiGet(LEASES, ids.stream().map(id -> (Object) id).toList());
        if (leases == null) { return; }

        var states = new HashMap<String, String>();
        jdbc.query("""
                SELECT r.request_id, r.status, o.status AS order_status
                FROM queued_order_request r LEFT JOIN confirm_order o ON o.id=r.order_id
                WHERE r.request_id IN (%s)
                """.formatted(String.join(",", Collections.nCopies(ids.size(), "?"))), rs -> {
            String state = rs.getString("order_status");
            states.put(rs.getString("request_id"), state == null ? rs.getString("status") : state);
        }, ids.toArray());

        for (int i = 0; i < ids.size(); i++) {
            String id = ids.get(i);
            Object lease = leases.get(i);
            if (lease == null) { continue; }
            String state = states.get(id);
            if ("S".equals(state)) {
                settle(id, "consume", now);
            } else if ("REJECTED".equals(state) || "C".equals(state) || "E".equals(state) || "F".equals(state)) {
                settle(id, "release", now);
            } else if (state == null) {
                String[] fields = lease.toString().split("\\|");
                if (Long.parseLong(fields[2]) <= now) {
                    // The unique receipt arbitrates with the consumer before Redis can return the permit.
                    // A concurrent successful consumer keeps its receipt and is reconciled on the next pass.
                    jdbc.update("""
                            INSERT INTO queued_order_request(request_id,member_id,status,message,completed_at)
                            VALUES(?,?,'REJECTED','准入等待超时，请使用新验证码重试',NOW(3))
                            ON DUPLICATE KEY UPDATE request_id=request_id
                            """, id, Long.parseLong(fields[1]));
                }
                settle(id, "poll", now);
            } else {
                // Once accepted, the order state owns the lease through cancellation or issuance.
                settle(id, "poll", now);
            }
        }
    }

    private void settle(String id, String action, long now) {
        redis.execute(SETTLE, List.of(LEASES, DUE), id, action, Long.toString(now + 400));
    }
}
