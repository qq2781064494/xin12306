package com.wei.xin12306.gateway.config;

import cn.hutool.jwt.JWT;
import cn.hutool.jwt.JWTUtil;
import org.junit.jupiter.api.Test;
import org.springframework.cloud.gateway.route.Route;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.mock.http.server.reactive.MockServerHttpRequest;
import org.springframework.mock.web.server.MockServerWebExchange;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Mono;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.cloud.gateway.support.ServerWebExchangeUtils.GATEWAY_ROUTE_ATTR;

class LoginMemberFilterTest {
    private static final String MEMBER = "test-member-key-not-used-by-the-agent";
    private static final String ASSERTION = "test-assertion-key-only-for-the-agent";
    private static final long ID = 1234567890123456789L;
    private final LoginMemberFilter filter = new LoginMemberFilter(MEMBER, ASSERTION);

    private static String token(long expiry) {
        return JWTUtil.createToken(Map.of("id", ID, "mobile", "private", "exp", expiry),
                MEMBER.getBytes(StandardCharsets.UTF_8));
    }

    private static MockServerWebExchange request(String route, String path, String... tokens) {
        var builder = MockServerHttpRequest.post(path)
                .header("X-Agent-Assertion", "forged")
                .header("X-Member-Id", "other-member")
                .header("Authorization", "Bearer private")
                .header("X-Service-Key", "forged")
                .header("Cookie", "token=private")
                .header("Idempotency-Key", "operation");
        if (tokens.length > 0) {
            builder.header("token", tokens);
        }
        var exchange = MockServerWebExchange.from(builder);
        // 模拟已由 Spring Gateway 选中的路由；不连接真实 Nacos 或下游服务。
        exchange.getAttributes().put(GATEWAY_ROUTE_ATTR, Route.async()
                .id(route).uri("http://127.0.0.1:8010").predicate(ignored -> true).build());
        return exchange;
    }

    private HttpHeaders forwarded(MockServerWebExchange exchange) {
        AtomicReference<ServerWebExchange> next = new AtomicReference<>();
        filter.filter(exchange, forwarded -> {
            next.set(forwarded);
            return Mono.empty();
        }).block();
        assertNotNull(next.get());
        return next.get().getRequest().getHeaders();
    }

    @Test
    void signsOnlyTrustedSubjectAndClipsToSessionExpiry() {
        long now = Instant.now().getEpochSecond();
        for (long expiry : new long[]{now + 30, now + 3600}) {
            var headers = forwarded(request("agent-api", "/agent-api/trips", token(expiry)));
            JWT assertion = JWT.of(headers.getFirst("X-Agent-Assertion"))
                    .setKey(ASSERTION.getBytes(StandardCharsets.UTF_8));
            assertTrue(assertion.validate(0));
            assertEquals("HS256", assertion.getAlgorithm());
            assertEquals(String.valueOf(ID), assertion.getPayload("sub"));
            assertEquals("xin12306-agent", assertion.getPayload("aud"));
            long issued = ((Number) assertion.getPayload("iat")).longValue();
            assertTrue(issued >= now);
            assertEquals(Math.min(expiry, issued + 60), ((Number) assertion.getPayload("exp")).longValue());
            assertNull(assertion.getPayload("mobile"));
            for (String name : new String[]{"token", "Authorization", "Cookie", "X-Member-Id", "X-Service-Key"}) {
                assertFalse(headers.containsKey(name), name);
            }
            assertEquals("operation", headers.getFirst("Idempotency-Key"));
        }
    }

    @Test
    void onlyTicketingGetsMemberToken() {
        String token = token(Instant.now().getEpochSecond() + 180);
        var headers = forwarded(request("ticketing-auth", "/ticketing-auth/delegations", token));
        assertEquals(token, headers.getFirst("token"));
        assertNull(headers.getFirst("X-Agent-Assertion"));
        assertNull(headers.getFirst("Authorization"));
        assertNull(headers.getFirst("X-Member-Id"));
    }

    @Test
    void rejectsAmbiguousOrInvalidSessionsEvenOnLegacyWhitelistPaths() {
        long now = Instant.now().getEpochSecond();
        String valid = token(now + 180);
        String noExpiry = JWTUtil.createToken(Map.of("id", ID), MEMBER.getBytes(StandardCharsets.UTF_8));
        for (String[] tokens : new String[][]{{}, {"invalid"}, {valid, valid}, {noExpiry}, {token(now - 1)}}) {
            var exchange = request("agent-api", "/agent-api/admin/hello", tokens);
            filter.filter(exchange, ignored -> fail("Untrusted identity forwarded")).block();
            assertEquals(HttpStatus.UNAUTHORIZED, exchange.getResponse().getStatusCode());
        }
    }

    @Test
    void refusesMissingOrReusedSigningKeysWithoutBreakingLegacyGateway() {
        assertThrows(IllegalStateException.class, () -> new LoginMemberFilter(MEMBER, MEMBER));
        assertThrows(IllegalStateException.class, () -> new LoginMemberFilter(MEMBER, "short"));
        var legacy = new LoginMemberFilter(MEMBER, "");
        var exchange = request("agent-api", "/agent-api/trips", token(Instant.now().getEpochSecond() + 180));
        legacy.filter(exchange, ignored -> fail("Unsigned identity forwarded")).block();
        assertEquals(HttpStatus.SERVICE_UNAVAILABLE, exchange.getResponse().getStatusCode());
        legacy.filter(request("member", "/member/member/login"), ignored -> Mono.empty()).block();
    }
}
