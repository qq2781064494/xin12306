package com.wei.xin12306.ticketingmcp;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.json.JsonMapper;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import com.wei.xin12306.ticketingmcp.security.Delegation;

import java.net.URI;
import java.time.Instant;
import java.util.Set;

/** 所有测试使用固定的虚构凭据，不加载本机 Nacos、会员数据或私有配置。 */
public final class TestFixtures {
    public static final String JWT_SECRET = "test-only-member-jwt-secret-12345";
    public static final ObjectMapper JSON = JsonMapper.builder().addModule(new JavaTimeModule()).build();
    public static TicketingMcpProperties properties(boolean queue) {
        return new TicketingMcpProperties(URI.create("http://127.0.0.1:8002/business"), URI.create("http://127.0.0.1:8001/member"),
                "test-only-reference-key-at-least-32-characters", java.util.List.of("http://localhost:9001"), queue, 120, 16, 1000, false, "");
    }
    public static Delegation grant(String member, Set<String> scopes) {
        return new Delegation("test-grant", member, "not-a-live-member-token", scopes,
                Set.of("991"), Set.of("a".repeat(64)), Instant.now().plusSeconds(600));
    }
    private TestFixtures() { }
}
