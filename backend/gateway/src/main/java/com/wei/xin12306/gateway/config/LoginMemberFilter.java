package com.wei.xin12306.gateway.config;

import cn.hutool.jwt.JWT;
import cn.hutool.jwt.JWTUtil;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.cloud.gateway.filter.GatewayFilterChain;
import org.springframework.cloud.gateway.filter.GlobalFilter;
import org.springframework.cloud.gateway.route.Route;
import org.springframework.core.Ordered;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Mono;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

import static org.springframework.cloud.gateway.support.ServerWebExchangeUtils.GATEWAY_ROUTE_ATTR;

/** 网关统一校验 JWT，避免未登录请求进入会员、订单和后台业务接口。 */
@Component
public class LoginMemberFilter implements GlobalFilter, Ordered {
    private static final String ASSERTION = "X-Agent-Assertion";
    private static final Set<String> PROXY_HEADERS = Set.of(
            "host", "content-type", "content-length", "accept", "origin", "accept-language",
            "x-request-id", "x-operation-id", "idempotency-key");
    private final byte[] signingKey;
    private final byte[] assertionKey;

    public LoginMemberFilter(@Value("${auth.jwt-secret}") String secret,
                             @Value("${agent.assertion-secret:}") String assertionSecret) {
        // 网关独立运行，启动时检查与会员服务共享的签名密钥。
        if (secret == null || secret.length() < 16) {
            throw new IllegalStateException("auth.jwt-secret must contain at least 16 characters");
        }
        signingKey = secret.getBytes(StandardCharsets.UTF_8);
        // 老环境尚未接入同行服务时，普通票务仍可运行，但不可签发任何 Agent 身份。
        assertionKey = assertionSecret.getBytes(StandardCharsets.UTF_8);
        if (!assertionSecret.isEmpty() && (assertionSecret.isBlank() || assertionKey.length < 32
                || assertionSecret.equals(secret))) {
            throw new IllegalStateException("Agent requires an independent signing key of at least 32 bytes");
        }
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, GatewayFilterChain chain) {
        String path = exchange.getRequest().getURI().getPath();
        Route route = exchange.getAttribute(GATEWAY_ROUTE_ATTR);
        // 以网关已匹配的路由为准，避免旧白名单的 /hello、/admin 等片段误放行。
        if (route != null && ("agent-api".equals(route.getId()) || "ticketing-auth".equals(route.getId()))) {
            return trustedProxy(exchange, chain, "agent-api".equals(route.getId()));
        }
        if (isWhiteListed(path)) {
            return chain.filter(exchange);
        }
        String token = exchange.getRequest().getHeaders().getFirst("token");
        if (verified(token) == null) {
            exchange.getResponse().setStatusCode(HttpStatus.UNAUTHORIZED);
            return exchange.getResponse().setComplete();
        }
        return chain.filter(exchange);
    }

    private boolean isWhiteListed(String path) {
        return path.equals("/app-config.json") || path.startsWith("/kb-api/")
                || path.endsWith("/member/login")
                || path.endsWith("/member/register")
                || path.endsWith("/member/send-code")
                || path.contains("/business/kaptcha")
                || path.contains("/admin")
                || path.contains("/redis")
                || path.contains("/hello");
    }

    private JWT verified(String token) {
        if (token == null || token.isBlank()) {
            return null;
        }
        try {
            // validate 同时检查签名和有效期，非法 token 不应继续转发。
            JWT jwt = JWTUtil.parseToken(token).setKey(signingKey);
            return "HS256".equals(jwt.getAlgorithm()) && jwt.validate(0) ? jwt : null;
        } catch (Exception ignored) {
            return null;
        }
    }

    private Mono<Void> trustedProxy(ServerWebExchange exchange, GatewayFilterChain chain, boolean agent) {
        var tokens = exchange.getRequest().getHeaders().get("token");
        String token = tokens != null && tokens.size() == 1 ? tokens.get(0) : null;
        JWT jwt = verified(token);
        long now = Instant.now().getEpochSecond();
        String id = jwt == null ? "" : String.valueOf(jwt.getPayload("id"));
        long expires;
        try {
            expires = jwt == null ? 0 : Long.parseLong(String.valueOf(jwt.getPayload("exp")));
        } catch (NumberFormatException malformed) {
            expires = 0;
        }
        if (!id.matches("[1-9][0-9]{0,18}") || expires <= now) {
            exchange.getResponse().setStatusCode(HttpStatus.UNAUTHORIZED);
            return exchange.getResponse().setComplete();
        }
        if (agent && assertionKey.length == 0) {
            exchange.getResponse().setStatusCode(HttpStatus.SERVICE_UNAVAILABLE);
            return exchange.getResponse().setComplete();
        }

        // 白名单重建请求头，丢弃客户端身份、Cookie 和内部服务密钥。JWT 只交给票务委托入口。
        HttpHeaders clean = new HttpHeaders();
        exchange.getRequest().getHeaders().forEach((name, values) -> {
            if (PROXY_HEADERS.contains(name.toLowerCase(Locale.ROOT))) {
                clean.addAll(name, values);
            }
        });
        if (agent) {
            clean.set(ASSERTION, JWTUtil.createToken(Map.of("sub", id, "aud", "xin12306-agent",
                    "iat", now, "exp", Math.min(expires, now + 60)), assertionKey));
        } else {
            clean.set("token", token);
        }
        var request = exchange.getRequest().mutate().headers(headers -> {
            headers.clear();
            headers.putAll(clean);
        }).build();
        return chain.filter(exchange.mutate().request(request).build());
    }

    @Override
    public int getOrder() {
        return 0;
    }
}
