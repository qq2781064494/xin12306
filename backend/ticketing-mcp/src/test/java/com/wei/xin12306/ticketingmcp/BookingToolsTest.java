package com.wei.xin12306.ticketingmcp;

import com.fasterxml.jackson.databind.JsonNode;
import com.wei.xin12306.ticketingmcp.client.TicketingClient;
import com.wei.xin12306.ticketingmcp.security.Delegation;
import com.wei.xin12306.ticketingmcp.security.ReferenceCodec;
import com.wei.xin12306.ticketingmcp.tool.TicketingTools;
import com.wei.xin12306.ticketingmcp.tool.ToolCatalog;
import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import java.time.Instant;
import java.util.*;

import static com.wei.xin12306.ticketingmcp.TestFixtures.*;
import static com.wei.xin12306.ticketingmcp.client.TicketingClient.Booking.*;
import static com.wei.xin12306.ticketingmcp.client.TicketingClient.Operation.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 受控假票务回执。覆盖签名、席别、组合去重、跨会员访问和原操作核单。 */
class BookingToolsTest {
    static final String OP = "a".repeat(32), OTHER = "b".repeat(32), SLOT = "d".repeat(32);
    static final String KEY = "test-only-not-a-real-bridge-credential";
    static final Set<String> BUY = Set.of("rail:read","passengers:read","booking:read","booking:write");
    static final Set<String> STOP = Set.of("rail:read","booking:read","booking:cancel");
    static final String TICKET = "9007199254740993";
    private final TicketingClient client = mock(TicketingClient.class);
    private final TicketingMcpProperties properties = configured(true, KEY);
    private final ReferenceCodec refs = new ReferenceCodec(properties, JSON);
    private final ToolCatalog catalog = new ToolCatalog(properties);
    private final TicketingTools tools = new TicketingTools(client, catalog, refs, JSON);
    private final Delegation buyer = permission("101", BUY, OP);
    private final Delegation cancel = permission("101", STOP, OP, OTHER);

    static TicketingMcpProperties configured(boolean writes, String key) {
        var p = properties(false);
        return new TicketingMcpProperties(p.businessUrl(), p.memberUrl(), p.referenceSecret(), p.allowedOrigins(), false,
                120, 16, 1000, writes, key);
    }
    static Delegation permission(String member, Set<String> scopes, String... ids) {
        return new Delegation("test", member, "fake", scopes, Set.of(), Set.of(), Instant.now().plusSeconds(600), Set.of(ids));
    }

    static JsonNode direct() throws Exception {
        return JSON.readTree("""
            {"total":1,"list":[{"id":"9007199254740993","date":"2089-12-31","departureDate":"2090-01-01",
            "arrivalDate":"2090-01-01","trainCode":"D1","start":"武昌","end":"长沙","startIndex":2,"endIndex":5,
            "startTime":"01:00:00","endTime":"03:00:00","edz":2,"edzPrice":123.45}]}
            """);
    }

    static JsonNode capacity() throws Exception {
        return JSON.readTree("""
            [{"status":"FEASIBLE_AT_CHECK","reason":"SNAPSHOT_ONLY","facts":[{"ticketId":"9007199254740993",
              "runDate":"2089-12-31","trainCode":"D1","start":"武昌","end":"长沙","startIndex":2,"endIndex":5,
              "departureDateTime":"2090-01-01T01:00+08:00","arrivalDateTime":"2090-01-01T03:00+08:00",
              "seatType":"2","remaining":2,"unitPriceCents":12345}]}]
            """);
    }

    static JsonNode status(boolean cancellation, String state) throws Exception {
        var row = JSON.createObjectNode();
        row.put("operationId", cancellation ? OTHER : OP).put("slotId", SLOT)
                .put("operationType", cancellation ? "CANCEL" : "PURCHASE")
                .put("intentId", (cancellation ? "c" : "e").repeat(32))
                .put("ticketId", TICKET).put("memberId", "secret-member").put("passengerNames", "secret-person")
                .put("confirmationRef", "secret-proof").put("version", 1).put("businessState", state)
                .put("runDate", "2089-12-31").put("trainCode", "D1").put("start", "武昌").put("end", "长沙")
                .put("seatType", "2").put("quantity", 1).put("unitPriceCents", 12345).put("totalCents", 12345)
                .put("departureDateTime", "2090-01-01T01:00+08:00").put("arrivalDateTime", "2090-01-01T03:00+08:00")
                .put("expiresAt", "2089-12-01T00:00:00Z").put("operationTerminal", "CANCELED".equals(state))
                .put("safeToRebook", false).put("cancelEligible", "WAITING".equals(state))
                .put("orderTerminal", "CANCELED".equals(state));
        if (cancellation || "WAITING".equals(state)) {
            row.put("orderId", "932874642412").put("requestId", "9".repeat(64))
                    .put("orderState", "CANCELED".equals(state) ? "CANCELED" : "WAITING");
        }
        return row;
    }

    private JsonNode call(String name, Delegation grant, Map<String, Object> args) {
        return JSON.valueToTree(tools.call(name, args, grant).structuredContent());
    }

    private JsonNode seat(Delegation owner, int people) throws Exception {
        when(client.get(eq(DIRECT), anyMap(), isNull(), any())).thenReturn(direct());
        return call("search_direct", owner, Map.of("date","2090-01-01","start","武昌","end","长沙",
                "seatType","2","passengers",people)).at("/data/items/0/offers/0");
    }

    @Test void exactQuoteIsBoundToPersonScheduleAmountAndQuantity() throws Exception {
        String offer = seat(buyer, 2).path("offerRef").asText();
        when(client.availability(anyMap(), any())).thenReturn(capacity());
        JsonNode first = call("check_offer", buyer, Map.of("offerRef", offer)).path("data");
        assertEquals("AVAILABLE", first.path("status").asText());
        assertEquals(24690, first.path("totalPriceCents").asLong());
        assertFalse(first.path("reserved").asBoolean());
        assertTrue(Instant.parse(first.path("expiresAt").asText()).isBefore(Instant.now().plusSeconds(61)));
        String quote = first.path("quoteRef").asText();
        assertEquals("AVAILABLE", call("check_offer", buyer, Map.of("offerRef",offer,"quoteRef",quote)).at("/data/status").asText());
        assertEquals("INVALID_REFERENCE", call("check_offer", permission("202", BUY, OP),
                Map.of("offerRef", offer)).at("/data/code").asText());
        assertEquals("INVALID_REFERENCE", call("check_offer", buyer,
                Map.of("offerRef",seat(buyer,1).path("offerRef").asText(),"quoteRef",quote)).at("/data/code").asText());
        assertEquals("INVALID_ARGUMENT", call("prepare_booking", buyer,
                Map.of("operationId",OP,"slotId",SLOT,"quoteRef",quote,"passengerRef","fake")).at("/data/code").asText());
    }

    @ParameterizedTest @CsvSource({"price,PRICE_CHANGED","schedule,SCHEDULE_CHANGED","none,INSUFFICIENT","missing,UNKNOWN"})
    void recheckNeverSilentlySubstitutesAnOffer(String field, String expected) throws Exception {
        var data = capacity();
        var row = (com.fasterxml.jackson.databind.node.ObjectNode) data.get(0);
        var fact = (com.fasterxml.jackson.databind.node.ObjectNode) row.at("/facts/0");
        switch (field) {
            case "price" -> fact.put("unitPriceCents", 12500);
            case "schedule" -> fact.put("runDate", "2090-01-01");
            case "none" -> row.put("status","INFEASIBLE").put("reason","INTERVAL_STOCK");
            case "missing" -> row.put("status","UNVERIFIED").put("reason","MISSING_INSTANCE");
        }
        when(client.availability(anyMap(), any())).thenReturn(data);
        var result = call("check_offer", buyer, Map.of("offerRef",seat(buyer,1).path("offerRef").asText()));
        assertEquals("OK", result.path("status").asText());
        assertEquals(expected, result.at("/data/status").asText());
        assertFalse(result.path("data").has("quoteRef"));
    }

    @Test void journeysUseTheSameOfferReferencesAndDoNotSellStandingSeats() throws Exception {
        when(client.get(eq(JOURNEYS), anyMap(), isNull(), any())).thenReturn(JSON.readTree("""
            {"items":[{"departureDateTime":"2090-01-01T01:00","arrivalDateTime":"2090-01-01T03:00",
            "price":123.45,"legs":[{"ticketId":"9007199254740993","runDate":"2089-12-31","trainCode":"D1",
            "start":"武昌","end":"长沙","startIndex":2,"endIndex":5,"departureDate":"2090-01-01",
            "arrivalDate":"2090-01-01","startTime":"01:00:00","endTime":"03:00:00",
            "offers":[{"code":"2","remaining":2,"price":123.45},{"code":"WZ","remaining":3,"price":123.45}]}]}]}
            """));
        var offers = call("search_journeys", buyer, Map.of("date","2090-01-01","start","武昌","end","长沙"))
                .at("/data/items/0/legs/0/offers");
        assertTrue(offers.get(0).has("capacityRef"));
        assertFalse(offers.get(1).has("capacityRef"));
        assertEquals("QUERY_ONLY", call("check_offer", buyer,
                Map.of("offerRef",offers.get(1).path("offerRef").asText())).at("/data/status").asText());
    }

    @Test void capacityAllowsAnonymousCrossMemberDemandButRejectsPersonalRefsAndContradictions() throws Exception {
        var other = permission("202", BUY, OTHER);
        var selection = seat(other, 1);
        when(client.availability(anyMap(), any())).thenReturn(capacity());
        var demand = Map.of("capacityRef",selection.path("capacityRef").asText(),"demandRef","B");
        var result = call("check_group_capacity", buyer, Map.of("combinations",
                List.of(Map.of("combinationId", "plan", "demands", List.of(demand,demand)))));
        assertEquals(1, result.at("/data/items/0/demandCount").asInt());
        assertFalse(result.toString().contains("ticketId"));
        for (String incorrect : List.of(selection.path("offerRef").asText(),seat(buyer, 2).path("capacityRef").asText())) {
            var bad = Map.of("capacityRef",incorrect,"demandRef","B");
            assertEquals("ERROR", call("check_group_capacity", buyer, Map.of("combinations",
                    List.of(Map.of("combinationId","plan","demands",List.of(demand,bad))))).path("status").asText());
        }
        verify(client, times(1)).availability(anyMap(), any());
    }

    @Test void noBookingWithoutSeparateBridgeCredentialAndOperationScope() {
        assertThrows(IllegalArgumentException.class, () -> configured(true, ""));
        assertFalse(new ToolCatalog(properties(false)).allowed("get_booking_status", buyer));
        var stopped = new ToolCatalog(configured(false, KEY));
        assertTrue(stopped.allowed("get_booking_status", buyer));
        assertFalse(stopped.allowed("submit_booking", buyer));
        assertFalse(catalog.allowed("prepare_booking", permission("101", Set.of("booking:read","booking:write"),OP)));
        assertFalse(catalog.allowed("cancel_queue", buyer));
        assertFalse(catalog.allowed("submit_booking", cancel));
        assertEquals("RESOURCE_NOT_ALLOWED", call("get_booking_status",buyer,Map.of("operationId",OTHER)).at("/data/code").asText());
        assertEquals("INVALID_ARGUMENT",call("get_booking_status",buyer,Map.of("operationId",OP,"token","forged")).at("/data/code").asText());
        verifyNoInteractions(client);
    }

    @Test void relativeSeatLayoutIsBoundToPersonQuantityAndSeatAndNeverASeatMap() throws Exception {
        String ref = seat(buyer, 1).path("offerRef").asText();
        when(client.get(eq(SEAT_OPTIONS), anyMap(), isNull(), eq(buyer))).thenReturn(JSON.valueToTree(Map.of(
                "check",capacity().get(0),"relativeColumns",List.of("A","B","C","D","F"),"relativeRows",List.of(1,2),
                "webPreferenceAllowed",false,"reason","BELOW_WEB_THRESHOLD","sell","sensitive-bitmap")));
        var result = call("get_seat_options",buyer,Map.of("offerRef",ref));
        assertTrue(result.at("/data/automaticAvailable").asBoolean());
        assertTrue(result.at("/data/mcpAutomaticOnly").asBoolean());
        assertEquals("A",result.at("/data/relativeColumns/0").asText());
        assertFalse(result.toString().contains("sensitive-bitmap"));
        assertEquals("INVALID_ARGUMENT",call("get_seat_options",buyer,Map.of("offerRef",ref,"passengers",2)).at("/data/code").asText());
        assertEquals("INVALID_ARGUMENT",call("get_seat_options",buyer,Map.of("offerRef",ref,"seatType","1")).at("/data/code").asText());
        assertEquals("INVALID_REFERENCE",call("get_seat_options",permission("202",BUY,OP),
                Map.of("offerRef",ref)).at("/data/code").asText());
        verify(client,times(1)).get(eq(SEAT_OPTIONS),anyMap(),isNull(),any());
    }

    @Test void fullHistoryRequiresAnIndependentGrantAndCanNeverAuthorizeCancellation() throws Exception {
        assertEquals(19,catalog.definitions().size());
        assertFalse(catalog.allowed("list_my_orders",buyer));
        assertFalse(catalog.allowed("list_my_orders",permission("101",Set.of("orders:read"))));
        var access = permission("101",Set.of("orders:list"));
        assertEquals("INVALID_ARGUMENT",call("list_my_orders",access,Map.of("memberId","other")).at("/data/code").asText());
        assertEquals("INVALID_ARGUMENT",call("list_my_orders",access,
                Map.of("fromDate","2031-03-21","toDate","2031-03-20")).at("/data/code").asText());
        when(client.get(eq(MY_ORDERS),anyMap(),isNull(),eq(access))).thenReturn(JSON.readTree("""
                {"total":1,"list":[{"orderId":"932874642412","orderState":"ISSUED","cancelEligible":true,
                  "trainCode":"D1","memberId":"private-member","tickets":"private-tickets"}]}
                """));
        var result = call("list_my_orders",access,Map.of("trainCode","d1"));
        assertEquals("PERSISTED_ORDERS_ONLY",result.at("/data/coverage").asText());
        assertFalse(result.at("/data/items/0/cancelEligible").asBoolean());
        assertFalse(result.toString().contains("private-"));
        assertFalse(result.toString().contains("932874642412"));
        String order = result.at("/data/items/0/orderRef").asText();
        assertThrows(ToolFailure.class,() -> refs.decode(access,"booking-order",order));
        verify(client).get(MY_ORDERS,Map.of("trainCode","D1","page",1,"size",10),null,access);
    }

    @Test void orderStatusIsRedactedAndCancellationNeedsTheOriginalOp() throws Exception {
        when(client.booking(eq(STATUS), eq(OP), anyMap(), any())).thenReturn(status(false, "WAITING"));
        var visible = call("get_booking_status", buyer, Map.of("operationId",OP));
        assertFalse(visible.toString().contains("932874642412"));
        assertFalse(visible.toString().contains("secret-"));
        assertFalse(visible.toString().contains("9".repeat(64)));
        String ref = visible.at("/data/orderRef").asText();
        var attempt = Map.<String,Object>of("operationId",OTHER,"orderRef",ref);
        var wrong = permission("101",STOP,OTHER,SLOT);
        assertEquals("RESOURCE_NOT_ALLOWED",call("prepare_queue_cancel",wrong,attempt).at("/data/code").asText());
        var another = permission("202",STOP,OP,OTHER);
        assertEquals("INVALID_REFERENCE",call("prepare_queue_cancel",another,attempt).at("/data/code").asText());
        when(client.booking(eq(PREPARE_CANCEL), isNull(), anyMap(), any())).thenReturn(status(true, "AWAITING_CONFIRMATION"));
        assertEquals("CANCEL",call("prepare_queue_cancel",cancel,attempt).at("/data/operationType").asText());
        verify(client).booking(eq(PREPARE_CANCEL),isNull(),eq(Map.of("operationId",OTHER,"orderId","932874642412")),eq(cancel));
    }

    @Test void intentCanNeverBeUsedForAnotherOperationOrToInjectCaptcha() throws Exception {
        when(client.booking(eq(STATUS), eq(OP), anyMap(), any())).thenReturn(status(false, "AWAITING_CONFIRMATION"));
        var result = call("get_booking_status", buyer, Map.of("operationId",OP));
        var args = new LinkedHashMap<String,Object>();
        args.put("intentRef", result.at("/data/intentRef").asText());
        args.put("operationId", OTHER); args.put("confirmationRef", "bcf_" + "f".repeat(43)); args.put("version",2);
        assertEquals("INVALID_REFERENCE",call("submit_booking",permission("101", BUY, OP, OTHER),args).at("/data/code").asText());
        assertEquals("INVALID_REFERENCE",call("cancel_queue",cancel,args).at("/data/code").asText());
        args.put("operationId", OP); args.put("imageCode","0000");
        assertEquals("INVALID_ARGUMENT",call("submit_booking",buyer,args).at("/data/code").asText());
        verify(client, never()).booking(eq(SUBMIT), anyString(), anyMap(), any());
    }
}
