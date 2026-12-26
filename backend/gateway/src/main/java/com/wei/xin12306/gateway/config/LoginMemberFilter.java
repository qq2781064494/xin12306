package com.wei.xin12306.gateway.config;

import cn.hutool.jwt.JWT;
import cn.hutool.jwt.JWTUtil;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.cloud.gateway.filter.GatewayFilterChain;
import org.springframework.cloud.gateway.filter.GlobalFilter;
import org.springframework.core.Ordered;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Mono;

import java.nio.charset.StandardCharsets;

/** 网关统一校验 JWT，避免未登录请求进入会员、订单和后台业务接口。 */
@Component
public class LoginMemberFilter implements GlobalFilter, Ordered {
    private final byte[] signingKey;

    public LoginMemberFilter(@Value("${auth.jwt-secret}") String secret) {
        // 网关独立运行，启动时检查与会员服务共享的签名密钥。
        if (secret == null || secret.length() < 16) {
            throw new IllegalStateException("auth.jwt-secret must contain at least 16 characters");
        }
        signingKey = secret.getBytes(StandardCharsets.UTF_8);
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, GatewayFilterChain chain) {
        String path = exchange.getRequest().getURI().getPath();
        if (isWhiteListed(path)) {
            return chain.filter(exchange);
        }
        String token = exchange.getRequest().getHeaders().getFirst("token");
        if (token == null || token.isBlank() || !valid(token)) {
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

    private boolean valid(String token) {
        try {
            // validate 同时检查签名和有效期，非法 token 不应继续转发。
            JWT jwt = JWTUtil.parseToken(token).setKey(signingKey);
            return jwt.validate(0);
        } catch (Exception ignored) {
            return false;
        }
    }

    @Override
    public int getOrder() {
        return 0;
    }
}
