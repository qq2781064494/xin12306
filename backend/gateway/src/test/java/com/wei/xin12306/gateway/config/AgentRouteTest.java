package com.wei.xin12306.gateway.config;

import cn.hutool.jwt.JWT;
import cn.hutool.jwt.JWTUtil;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.*;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT, properties = {
        "spring.cloud.bootstrap.enabled=false", "spring.cloud.nacos.config.enabled=false",
        "spring.cloud.nacos.discovery.enabled=false", "spring.cloud.discovery.enabled=false",
        "spring.config.import=file:../../config/nacos/GATEWAY/runtime.yaml",
        "services.gateway.port=0", "services.knowledge.url=http://127.0.0.1:1",
        "auth.jwt-secret=test-member-secret-for-the-gateway",
        "agent.assertion-secret=test-assertion-secret-for-the-gateway"
})
class AgentRouteTest {
    @LocalServerPort int port;
    private static HttpServer server;
    private static final AtomicReference<Seen> received = new AtomicReference<>();
    private record Seen(String path, String host, String token, String assertion, String body) {}

    @DynamicPropertySource
    static void downstream(DynamicPropertyRegistry properties) throws IOException {
        // 复用真实路由模板，只覆盖目的地址；本机替身不记录或回显任何外部凭据。
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            var headers = exchange.getRequestHeaders();
            received.set(new Seen(exchange.getRequestURI().toString(), headers.getFirst("Host"),
                    headers.getFirst("token"), headers.getFirst("X-Agent-Assertion"),
                    new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8)));
            exchange.getResponseHeaders().set("Access-Control-Allow-Origin", "http://localhost:9000");
            exchange.sendResponseHeaders(204, -1);
            exchange.close();
        });
        server.start();
        String address = "http://127.0.0.1:" + server.getAddress().getPort();
        properties.add("services.agent.url", () -> address);
        properties.add("services.ticketing-mcp.url", () -> address);
    }

    @AfterAll
    static void close() {
        if (server != null) {
            server.stop(0);
        }
    }

    @Test
    void realRoutePreservesApiPathAndRewritesOnlyGrantEndpoint() throws Exception {
        String token = JWTUtil.createToken(Map.of("id", 123L, "exp", Instant.now().getEpochSecond() + 300),
                "test-member-secret-for-the-gateway".getBytes(StandardCharsets.UTF_8));
        var http = HttpClient.newHttpClient();
        for (String path : new String[]{"/agent-api/trips/abc?seq=2", "/ticketing-auth/delegations"}) {
            var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                    .header("token", token).header("X-Agent-Assertion", "forged")
                    .header("Origin", "http://localhost:9000").header("Content-Type", "application/json")
                    .timeout(Duration.ofSeconds(10)).POST(HttpRequest.BodyPublishers.ofString("{}")).build();
            var response = http.send(request, HttpResponse.BodyHandlers.discarding());
            assertEquals(204, response.statusCode());
            Seen seen = received.getAndSet(null);
            assertEquals("127.0.0.1:" + server.getAddress().getPort(), seen.host());
            assertEquals("{}", seen.body());
            if (path.startsWith("/agent-api/")) {
                assertEquals(path, seen.path());
                assertNull(seen.token());
                assertEquals("123", JWT.of(seen.assertion()).getPayload("sub"));
            } else {
                assertEquals("/auth/delegations", seen.path());
                assertEquals(token, seen.token());
                assertNull(seen.assertion());
                assertEquals(1, response.headers().allValues("Access-Control-Allow-Origin").size());
            }
        }
    }
}
