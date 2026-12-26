package com.wei.xin12306.common.config;

import com.wei.xin12306.common.util.JwtUtil;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Configuration;

/** Ticketing consumers initialize the same signing configuration loaded from Nacos. */
@Configuration
@ConditionalOnProperty(name = "auth.jwt-secret")
public class JwtConfiguration {
    public JwtConfiguration(@Value("${auth.jwt-secret}") String secret) {
        JwtUtil.configure(secret);
    }
}
