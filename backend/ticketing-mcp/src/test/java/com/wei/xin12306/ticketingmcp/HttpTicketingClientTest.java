package com.wei.xin12306.ticketingmcp;

import com.sun.net.httpserver.HttpServer;
import com.wei.xin12306.ticketingmcp.client.HttpTicketingClient;
import org.junit.jupiter.api.*;

import java.net.InetSocketAddress;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicReference;

import static com.wei.xin12306.ticketingmcp.TestFixtures.*;
import static com.wei.xin12306.ticketingmcp.client.TicketingClient.Operation.*;
import static com.wei.xin12306.ticketingmcp.client.TicketingClient.Booking.*;
import static org.junit.jupiter.api.Assertions.*;

/** 真实 HTTP 客户端契约测试，后端响应由本机虚构服务提供，不调用实际票务系统。 */
class HttpTicketingClientTest {
    private HttpServer server;
    private HttpTicketingClient client;
    private int status;
    private String body;
    private long bodyDelayMillis;
    private final AtomicReference<String> request = new AtomicReference<>();
    private final AtomicReference<String> bridge = new AtomicReference<>();
    @BeforeEach void setup() throws Exception {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            bridge.set(exchange.getRequestHeaders().getFirst("X-Ticketing-Key"));
            request.set(exchange.getRequestMethod() + " " + exchange.getRequestURI() + " " + exchange.getRequestHeaders().getFirst("token"));
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8); exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, bytes.length);
            if (bodyDelayMillis > 0) {
                try { Thread.sleep(bodyDelayMillis); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
            }
            exchange.getResponseBody().write(bytes); exchange.close();
        }); server.start();
        String base = "http://127.0.0.1:" + server.getAddress().getPort();
        client = new HttpTicketingClient(new TicketingMcpProperties(URI.create(base + "/business"), URI.create(base + "/member"),
                "test-only-reference-secret-123456789", List.of("http://localhost:9001"), true, 120, 16, 1000, false, ""), JSON);
        status = 200; body = "{\"success\":true,\"content\":{\"total\":0,\"list\":[]}}";
    }
    @AfterEach void stop() { server.stop(0); }
    @Test void callsOnlyExistingMemberEndpointWithServerSideCredential() {
        assertEquals(0, client.get(PASSENGERS, Map.of("page", 1, "size", 10), null, grant("1", Set.of())).path("total").asInt());
        assertTrue(request.get().startsWith("GET /member/passenger/query-list?")); assertTrue(request.get().endsWith("not-a-live-member-token"));
    }
    @Test void chineseStationsAreEncodedAndLongIdsArePreserved() {
        body = "{\"success\":true,\"content\":{\"id\":\"9007199254740993\"}}";
        var result = client.get(DIRECT, Map.of("start", "上海虹桥", "end", "北京南"), null, grant("1", Set.of()));
        assertEquals("9007199254740993", result.path("id").asText()); assertTrue(request.get().contains("%E4%B8%8A"));
    }
    @Test void anonymousAvailabilityUsesTheReadOnlyBatchRoute() {
        body = "{\"success\":true,\"content\":[{\"status\":\"UNVERIFIED\"}]}";
        var result = client.availability(Map.of("combinations", List.of()), grant("1", Set.of("rail:read")));
        assertEquals("UNVERIFIED", result.at("/0/status").asText());
        assertEquals("POST /business/rail-availability/check not-a-live-member-token", request.get());
        assertNull(bridge.get());
    }
    @Test void bookingCannotRouteToArbitraryIntentsAndStatusErrorsAreNotFinalStates() {
        String base = "http://127.0.0.1:" + server.getAddress().getPort();
        var properties = new TicketingMcpProperties(URI.create(base + "/business"), URI.create(base + "/member"),
                "test-only-reference-secret-123456789", List.of("http://localhost:9001"),
                true,120,16,1000,true,BookingToolsTest.KEY);
        var authorized = new HttpTicketingClient(properties, JSON);
        var grant = BookingToolsTest.permission("1",BookingToolsTest.BUY,BookingToolsTest.OP);
        var payload = Map.<String,Object>of("operationId",BookingToolsTest.OP);
        assertThrows(ToolFailure.class, () -> authorized.booking(SUBMIT,"../other",payload,grant));
        assertThrows(ToolFailure.class, () -> client.booking(PREPARE,null,payload,grant));
        assertNull(request.get());
        authorized.booking(SUBMIT,"1".repeat(32),payload,grant);
        assertEquals("POST /business/internal/ticketing/intents/" + "1".repeat(32) + "/submit fake",request.get());
        assertEquals(BookingToolsTest.KEY,bridge.get());
        for (int code : List.of(404,409)) {
            status = code;
            var failure = assertThrows(ToolFailure.class, () -> authorized.booking(STATUS,BookingToolsTest.OP,Map.of(),grant));
            assertEquals(code == 404 ? "BOOKING_NOT_FOUND" : "BOOKING_CONFLICT", failure.code());
        }
        assertEquals("GET /business/internal/ticketing/operations/" + BookingToolsTest.OP + " fake",request.get());
        status = 200;
        authorized.get(DIRECT,Map.of(),null,grant);
        assertNull(bridge.get());
    }
    @Test void http200BusinessFailureIsNotEmptySuccess() {
        body = "{\"success\":false,\"message\":\"secret-sql\",\"content\":null}";
        var failure = assertThrows(ToolFailure.class, () -> client.get(STATIONS, Map.of(), null, grant("1", Set.of())));
        // 必须先识别业务失败，且不回传后端错误正文。
        assertEquals("UPSTREAM_BUSINESS_ERROR", failure.code()); assertFalse(failure.getMessage().contains("secret-sql"));
    }
    @Test void httpUnauthorizedIsSeparatedFromInventoryFailure() {
        status = 401; var failure = assertThrows(ToolFailure.class, () -> client.get(STATIONS, Map.of(), null, grant("1", Set.of())));
        assertEquals("UPSTREAM_UNAUTHORIZED", failure.code());
    }
    @Test void rejectsMalformedEnvelopeAndOversizedBody() {
        body = "{\"content\":[]}";
        assertEquals("UPSTREAM_INVALID_RESPONSE", assertThrows(ToolFailure.class, () -> client.get(STATIONS, Map.of(), null, grant("1", Set.of()))).code());
        body = "x".repeat(2 * 1024 * 1024 + 1);
        assertEquals("UPSTREAM_RESPONSE_TOO_LARGE", assertThrows(ToolFailure.class, () -> client.get(STATIONS, Map.of(), null, grant("1", Set.of()))).code());
    }
    @Test void cannotAppendAnArbitraryPathToAWhitelistedOperation() {
        assertThrows(ToolFailure.class, () -> client.get(QUEUE, Map.of(), "../admin", grant("1", Set.of())));
        assertNull(request.get());
    }
    @Test void deadlineAlsoCoversSlowResponseBody() {
        bodyDelayMillis = 1500;
        assertEquals("UPSTREAM_TIMEOUT", assertThrows(ToolFailure.class, () -> client.get(STATIONS, Map.of(), null, grant("1", Set.of()))).code());
    }
}
