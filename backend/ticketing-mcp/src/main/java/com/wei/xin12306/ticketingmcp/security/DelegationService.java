package com.wei.xin12306.ticketingmcp.security;

import cn.hutool.crypto.GlobalBouncyCastleProvider;
import cn.hutool.jwt.JWT;
import com.wei.xin12306.ticketingmcp.ToolFailure;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.time.Instant;
import java.util.Base64;
import java.util.Set;
import java.util.UUID;

@Service
public class DelegationService {
    public static final Set<String> SCOPES = Set.of("rail:read", "passengers:read", "tickets:read", "orders:read", "admission:read",
            "orders:list", "booking:read", "booking:write", "booking:cancel");
    private final byte[] jwtKey;
    private final DelegationStore store;
    public DelegationService(@Value("${auth.jwt-secret}") String jwtSecret, DelegationStore store) {
        if (jwtSecret.length() < 16) { throw new IllegalStateException("Missing member JWT configuration"); }
        jwtKey = jwtSecret.getBytes(StandardCharsets.UTF_8); this.store = store;
    }
    private record Member(String id, Instant expiresAt) { }
    private Member member(String token) {
        try {
            // 使用和 Member 相同的 Hutool JWT 校验，固定签名算法并要求明确的到期时间。
            GlobalBouncyCastleProvider.setUseBouncyCastle(false);
            JWT jwt = JWT.of(token).setKey(jwtKey);
            if (!"HS256".equals(jwt.getAlgorithm()) || !jwt.validate(0)) { throw new ToolFailure("UNAUTHENTICATED"); }
            String id = String.valueOf(jwt.getPayload("id"));
            Instant expiry = Instant.ofEpochSecond(Long.parseLong(String.valueOf(jwt.getPayload("exp"))));
            if (!id.matches("[1-9][0-9]{0,18}") || !expiry.isAfter(Instant.now())) { throw new ToolFailure("UNAUTHENTICATED"); }
            return new Member(id, expiry);
        } catch (RuntimeException malformed) { throw new ToolFailure("UNAUTHENTICATED"); }
    }
    public record Issued(String accessToken, Delegation delegation) {
        @Override public String toString() { return "Issued[redacted]"; }
    }
    public Issued issue(String memberToken, Set<String> scopes, Set<String> orders, Set<String> requests, int seconds) {
        return issue(memberToken, scopes, orders, requests, seconds, Set.of());
    }
    public Issued issue(String memberToken, Set<String> scopes, Set<String> orders, Set<String> requests, int seconds,
                        Set<String> operations) {
        Member member = member(memberToken);
        if (scopes == null || scopes.isEmpty() || scopes.stream().anyMatch(s -> s == null || !SCOPES.contains(s))
                || seconds < 60 || seconds > 3600
                || operations == null || operations.size() > 20
                || scopes.contains("orders:list") && !operations.isEmpty()
                || operations.stream().anyMatch(op -> op == null || !op.matches("[a-f0-9]{32}"))
                || scopes.stream().anyMatch(s -> s.startsWith("booking:")) == operations.isEmpty()
                || (scopes.contains("booking:write") || scopes.contains("booking:cancel")) && !scopes.contains("booking:read")
                || orders == null || orders.size() > 20 || requests == null || requests.size() > 20
                || orders.stream().anyMatch(id -> id == null || !id.matches("[1-9][0-9]{0,18}"))
                || requests.stream().anyMatch(id -> id == null || !id.matches("[0-9a-f]{64}"))) {
            throw new ToolFailure("INVALID_ARGUMENT");
        }
        Instant expires = Instant.now().plusSeconds(seconds);
        if (expires.isAfter(member.expiresAt())) { expires = member.expiresAt(); }
        byte[] random = new byte[32]; new SecureRandom().nextBytes(random);
        String bearer = "tmcp_" + Base64.getUrlEncoder().withoutPadding().encodeToString(random);
        Delegation grant = new Delegation(UUID.randomUUID().toString(), member.id(), memberToken,
                Set.copyOf(scopes), Set.copyOf(orders), Set.copyOf(requests), expires, operations);
        store.save(bearer, grant);
        return new Issued(bearer, grant);
    }
    public Delegation authenticate(String authorization) {
        if (authorization == null || !authorization.matches("Bearer tmcp_[A-Za-z0-9_-]{43}")) { throw new ToolFailure("UNAUTHENTICATED"); }
        Delegation grant = store.find(authorization.substring(7));
        if (grant == null || !grant.expiresAt().isAfter(Instant.now())) { throw new ToolFailure("UNAUTHENTICATED"); }
        Member member = member(grant.memberToken());
        if (!grant.memberId().equals(member.id())) { throw new ToolFailure("UNAUTHENTICATED"); }
        return grant;
    }
    public void revoke(String authorization) {
        authenticate(authorization);
        store.revoke(authorization.substring(7));
    }
}
