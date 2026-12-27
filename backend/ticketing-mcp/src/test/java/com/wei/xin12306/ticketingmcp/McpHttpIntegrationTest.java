package com.wei.xin12306.ticketingmcp;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.ticketingmcp.client.TicketingClient;
import com.wei.xin12306.ticketingmcp.security.DelegationStore;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.http.*;

import java.nio.file.Path;
import java.time.Instant;
import java.util.Map;
import java.util.Set;

import static com.wei.xin12306.ticketingmcp.TestFixtures.JWT_SECRET;
import static com.wei.xin12306.ticketingmcp.client.TicketingClient.Operation.STATIONS;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** 使用真实嵌入式 Tomcat、SDK 和 HTTP 请求，外部票务与 Redis 用隔离替身。 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT, properties = {
        "spring.cloud.bootstrap.enabled=false", "spring.cloud.nacos.config.enabled=false", "spring.cloud.nacos.discovery.enabled=false",
        "server.address=127.0.0.1", "auth.jwt-secret=" + JWT_SECRET,
        "ticketing.mcp.business-url=http://127.0.0.1:8002/business", "ticketing.mcp.member-url=http://127.0.0.1:8001/member",
        "ticketing.mcp.reference-secret=test-only-reference-secret-at-least-32-characters",
        "ticketing.mcp.booking-enabled=true", "ticketing.mcp.booking-bridge-key=" + BookingToolsTest.KEY,
        "ticketing.mcp.allowed-origins[0]=http://localhost:9001", "ticketing.mcp.queue-status-enabled=false",
        "ticketing.mcp.requests-per-minute=120", "ticketing.mcp.max-concurrent-requests=16", "ticketing.mcp.read-timeout-millis=1000",
        "logging.level.io.modelcontextprotocol=OFF"})
class McpHttpIntegrationTest {
    @LocalServerPort int port;
    @Autowired TestRestTemplate http;
    @Autowired ObjectMapper json;
    @MockBean DelegationStore store;
    @MockBean TicketingClient client;
    private final java.util.concurrent.ConcurrentMap<String, com.wei.xin12306.ticketingmcp.security.Delegation> grants = new java.util.concurrent.ConcurrentHashMap<>();
    @BeforeEach void setup() throws Exception {
        grants.clear();
        doAnswer(call -> { grants.put(call.getArgument(0), call.getArgument(1)); return null; }).when(store).save(anyString(), any());
        when(store.find(anyString())).thenAnswer(call -> grants.get(call.getArgument(0)));
        doAnswer(call -> { grants.remove(call.getArgument(0)); return null; }).when(store).revoke(anyString());
        when(store.allowRequest(anyString(), anyInt())).thenReturn(true);
        when(client.get(eq(STATIONS), anyMap(), isNull(), any())).thenReturn(json.readTree("[{\"name\":\"上海虹桥\",\"namePinyin\":\"shanghaihongqiao\",\"namePy\":\"shhq\"}]"));
    }
    private HttpHeaders headers(String bearer) {
        var headers = new HttpHeaders(); headers.setContentType(MediaType.APPLICATION_JSON);
        headers.set("Accept", "application/json, text/event-stream");
        if (bearer != null) { headers.setBearerAuth(bearer); }
        return headers;
    }
    private String issue(Set<String> scopes) {
        return issue(scopes, Set.of());
    }
    private String issue(Set<String> scopes, Set<String> operations) {
        var headers = headers(null); headers.set("token", DelegationServiceTest.memberToken("1", Instant.now().plusSeconds(600).getEpochSecond()));
        var result = http.exchange("/auth/delegations", HttpMethod.POST,
                new HttpEntity<>(Map.of("scopes", scopes, "orderIds", Set.of(), "requestIds", Set.of(), "ttlSeconds", 300,
                        "operationIds", operations), headers), JsonNode.class);
        assertEquals(HttpStatus.OK, result.getStatusCode()); assertEquals("no-store", result.getHeaders().getCacheControl());
        return result.getBody().path("accessToken").asText();
    }
    private ResponseEntity<JsonNode> rpc(String bearer, String method, Map<String, Object> params) {
        return http.exchange("/mcp", HttpMethod.POST, new HttpEntity<>(Map.of("jsonrpc", "2.0", "id", "test", "method", method, "params", params), headers(bearer)), JsonNode.class);
    }
    @Test void officialTransportInitializesListsScopedToolsAndCallsExistingApi() {
        String token = issue(Set.of("rail:read"));
        var initialized = rpc(token, "initialize", Map.of("protocolVersion", "2025-11-25", "capabilities", Map.of(), "clientInfo", Map.of("name", "test", "version", "1")));
        assertEquals(HttpStatus.OK, initialized.getStatusCode()); assertEquals("xin12306-ticketing", initialized.getBody().at("/result/serverInfo/name").asText());
        var listed = rpc(token, "tools/list", Map.of()); assertEquals(9, listed.getBody().at("/result/tools").size());
        var result = rpc(token, "tools/call", Map.of("name", "resolve_station", "arguments", Map.of("query", "shhq")));
        assertEquals("上海虹桥", result.getBody().at("/result/structuredContent/data/items/0/name").asText());
        assertFalse(result.getBody().at("/result/isError").asBoolean());
        var hidden = rpc(token, "tools/call", Map.of("name", "list_my_passengers", "arguments", Map.of()));
        assertTrue(hidden.getBody().at("/result/isError").asBoolean()); assertEquals("TOOL_NOT_ALLOWED", hidden.getBody().at("/result/structuredContent/data/code").asText());
    }
    @Test void authenticationIsRequiredForEveryRequestAndRevocationIsImmediate() {
        assertEquals(HttpStatus.UNAUTHORIZED, rpc(null, "tools/list", Map.of()).getStatusCode());
        String token = issue(Set.of("rail:read")); assertEquals(HttpStatus.OK, rpc(token, "tools/list", Map.of()).getStatusCode());
        var revoked = http.exchange("/auth/delegations/current", HttpMethod.DELETE, new HttpEntity<>(headers(token)), String.class);
        assertEquals(HttpStatus.NO_CONTENT, revoked.getStatusCode()); assertEquals(HttpStatus.UNAUTHORIZED, rpc(token, "tools/list", Map.of()).getStatusCode());
    }
    @Test void connectorCanCheckTheOwnerWithoutReceivingTheUnderlyingLogin() {
        String token = issue(Set.of("rail:read"));
        var request = new HttpEntity<>(headers(token));
        var response = http.exchange("/auth/delegations/current", HttpMethod.GET, request, JsonNode.class);
        var grant = response.getBody();
        assertEquals(3, grant.size());
        assertEquals("1", grant.path("memberId").asText());
        assertEquals("rail:read", grant.at("/scopes/0").asText());
        assertTrue(Instant.parse(grant.path("expiresAt").asText()).isAfter(Instant.now()));
        grants.clear();
        assertEquals(HttpStatus.UNAUTHORIZED, http.exchange("/auth/delegations/current",
                HttpMethod.GET, request, JsonNode.class).getStatusCode());
    }
    @Test void rejectsUntrustedOriginBodyLimitAndRateLimit() throws Exception {
        String token = issue(Set.of("rail:read"));
        // HttpURLConnection 会丢弃 Origin；用 JDK HttpClient 确实发送跨域头。
        var request = java.net.http.HttpRequest.newBuilder(java.net.URI.create("http://127.0.0.1:" + port + "/mcp"))
                .header("Origin", "https://untrusted.invalid").header("Authorization", "Bearer " + token)
                .header("Content-Type", "application/json").header("Accept", "application/json, text/event-stream")
                .POST(java.net.http.HttpRequest.BodyPublishers.ofString("{}")).build();
        var response = java.net.http.HttpClient.newHttpClient().send(request, java.net.http.HttpResponse.BodyHandlers.ofString());
        assertEquals(403, response.statusCode());
        assertEquals(HttpStatus.PAYLOAD_TOO_LARGE, http.exchange("/mcp", HttpMethod.POST, new HttpEntity<>("x".repeat(65537), headers(token)), String.class).getStatusCode());
        when(store.allowRequest(anyString(), anyInt())).thenReturn(false);
        assertEquals(HttpStatus.TOO_MANY_REQUESTS, rpc(token, "tools/list", Map.of()).getStatusCode());
    }
    @Test void redisFailureDeniesRequestRatherThanTrustingPriorSession() {
        String token = issue(Set.of("rail:read")); when(store.find(anyString())).thenThrow(new IllegalStateException("private-redis-endpoint"));
        var result = rpc(token, "tools/list", Map.of()); assertEquals(HttpStatus.SERVICE_UNAVAILABLE, result.getStatusCode());
        assertFalse(String.valueOf(result.getBody()).contains("private-redis-endpoint"));
    }
    @Test void officialPythonSdkInteroperates() throws Exception {
        Path root = Path.of(System.getProperty("user.dir")).toAbsolutePath().getParent().getParent();
        Path python = root.resolve(".venv/bin/python");
        org.junit.jupiter.api.Assumptions.assumeTrue(java.nio.file.Files.isExecutable(python), "Optional Python interoperability check requires project .venv");
        String token = issue(Set.of("rail:read"));
        var process = new ProcessBuilder(python.toString(), root.resolve("backend/ticketing-mcp/tests/protocol_smoke.py").toString(),
                "--url", "http://127.0.0.1:" + port + "/mcp").redirectErrorStream(true);
        process.environment().put("TICKETING_MCP_ACCESS_TOKEN", token);
        Process running = process.start();
        boolean completed = running.waitFor(25, java.util.concurrent.TimeUnit.SECONDS);
        if (!completed) { running.destroyForcibly(); }
        assertTrue(completed, "Python protocol check timed out");
        String output = new String(running.getInputStream().readAllBytes(), java.nio.charset.StandardCharsets.UTF_8);
        assertEquals(0, running.exitValue(), output); assertTrue(output.contains("MCP_PROTOCOL_OK"));
    }
    @Test void realAgentBookingConnectorUsesBothDelegationsAgainstIsolatedTransport() throws Exception {
        var root = Path.of(System.getProperty("user.dir")).toAbsolutePath().getParent().getParent();
        var python = root.resolve(".venv/bin/python");
        org.junit.jupiter.api.Assumptions.assumeTrue(java.nio.file.Files.isExecutable(python), "Optional Python interop requires .venv");
        var purchase = issue(BookingToolsTest.BUY, Set.of(BookingToolsTest.OP));
        var cancel = issue(BookingToolsTest.STOP, Set.of(BookingToolsTest.OP, BookingToolsTest.OTHER));
        when(client.get(eq(TicketingClient.Operation.WINDOW), anyMap(), isNull(), any())).thenReturn(json.readTree("""
                {"status":"READY","businessDate":"2089-12-30","windowStart":"2089-12-30","windowEnd":"2090-01-04"}
                """));
        when(client.get(eq(TicketingClient.Operation.DIRECT), anyMap(), isNull(), any())).thenReturn(BookingToolsTest.direct());
        when(client.get(eq(TicketingClient.Operation.PASSENGERS), anyMap(), isNull(), any())).thenReturn(
                json.readTree("{\"total\":1,\"list\":[{\"id\":\"100\",\"name\":\"张三\",\"type\":\"1\"}]}"));
        when(client.availability(anyMap(), any())).thenReturn(BookingToolsTest.capacity());
        when(client.booking(any(), nullable(String.class), anyMap(), any())).thenAnswer(call -> {
            TicketingClient.Booking action = call.getArgument(0);
            return switch (action) {
                case PREPARE -> BookingToolsTest.status(false,"AWAITING_CONFIRMATION");
                case PREPARE_CANCEL -> BookingToolsTest.status(true,"AWAITING_CONFIRMATION");
                case SUBMIT, STATUS -> BookingToolsTest.status(false,"WAITING");
                case CANCEL -> BookingToolsTest.status(true,"CANCELED");
            };
        });
        var process = new ProcessBuilder(python.toString(),
                root.resolve("backend/ticketing-mcp/tests/booking_connector_smoke.py").toString(),
                Integer.toString(port)).redirectErrorStream(true);
        process.environment().put("TEST_PURCHASE", purchase);
        process.environment().put("TEST_CANCEL", cancel);
        var running = process.start();
        if (!running.waitFor(25, java.util.concurrent.TimeUnit.SECONDS)) { running.destroyForcibly(); fail("Protocol timeout"); }
        String output = new String(running.getInputStream().readAllBytes(), java.nio.charset.StandardCharsets.UTF_8);
        assertEquals(0, running.exitValue(), output);
        assertTrue(output.contains("BOOKING_PROTOCOL_OK"));
        verify(client).booking(eq(TicketingClient.Booking.PREPARE), isNull(),
                argThat(body -> java.util.List.of("100").equals(body.get("passengerIds"))
                        && BookingToolsTest.TICKET.equals(body.get("ticketId")) && !body.containsKey("quoteRef")), any());
    }
}
