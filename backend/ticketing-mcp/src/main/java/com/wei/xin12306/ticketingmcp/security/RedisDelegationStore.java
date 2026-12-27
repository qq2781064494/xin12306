package com.wei.xin12306.ticketingmcp.security;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.time.Instant;
import java.util.HexFormat;
import java.util.List;

@Component
public class RedisDelegationStore implements DelegationStore {
    private static final DefaultRedisScript<Long> RATE = new DefaultRedisScript<>(
            "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],60) end; return n", Long.class);
    private final StringRedisTemplate redis;
    private final ObjectMapper mapper;
    public RedisDelegationStore(StringRedisTemplate redis, ObjectMapper mapper) {
        this.redis = redis; this.mapper = mapper;
    }
    private static String key(String bearer) {
        // Redis key 和日志中均不出现可直接使用的访问凭据。
        try {
            return "ticketing-mcp:grant:" + HexFormat.of().formatHex(
                    MessageDigest.getInstance("SHA-256").digest(bearer.getBytes(StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException impossible) { throw new IllegalStateException(impossible); }
    }
    @Override public void save(String bearer, Delegation delegation) {
        try {
            redis.opsForValue().set(key(bearer), mapper.writeValueAsString(delegation),
                    Duration.between(Instant.now(), delegation.expiresAt()));
        } catch (java.io.IOException invalid) { throw new IllegalStateException("Cannot persist delegation"); }
    }
    @Override public Delegation find(String bearer) {
        String value = redis.opsForValue().get(key(bearer));
        if (value == null) { return null; }
        try { return mapper.readValue(value, Delegation.class); }
        catch (java.io.IOException invalid) { throw new IllegalStateException("Invalid stored delegation"); }
    }
    @Override public void revoke(String bearer) { redis.delete(key(bearer)); }
    @Override public boolean allowRequest(String memberId, int limit) {
        Long count = redis.execute(RATE, List.of("ticketing-mcp:rate:" + memberId));
        return count != null && count <= limit;
    }
}
