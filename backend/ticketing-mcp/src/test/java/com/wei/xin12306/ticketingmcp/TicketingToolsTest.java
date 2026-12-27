package com.wei.xin12306.ticketingmcp;

import com.fasterxml.jackson.databind.JsonNode;
import com.wei.xin12306.ticketingmcp.client.TicketingClient;
import com.wei.xin12306.ticketingmcp.security.Delegation;
import com.wei.xin12306.ticketingmcp.security.ReferenceCodec;
import com.wei.xin12306.ticketingmcp.tool.TicketingTools;
import com.wei.xin12306.ticketingmcp.tool.ToolCatalog;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import java.time.LocalDate;
import java.time.ZoneId;
import java.util.Map;
import java.util.Set;

import static com.wei.xin12306.ticketingmcp.TestFixtures.*;
import static com.wei.xin12306.ticketingmcp.client.TicketingClient.Operation.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class TicketingToolsTest {
    private TicketingClient client;
    private TicketingTools tools;
    private ToolCatalog catalog;
    private ReferenceCodec refs;
    private Delegation grant;
    @BeforeEach void setup() {
        client = mock(TicketingClient.class); catalog = new ToolCatalog(properties(true)); refs = new ReferenceCodec(properties(true), JSON);
        tools = new TicketingTools(client, catalog, refs, JSON);
        grant = grant("1", Set.of("rail:read", "passengers:read", "tickets:read", "orders:read", "admission:read"));
    }
    private JsonNode call(String tool, Map<String, Object> args) { return JSON.valueToTree(tools.call(tool, args, grant).structuredContent()); }
    @Test void dictionaryProjectsOnlyMatchedPublicFields() throws Exception {
        when(client.get(eq(STATIONS), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("""
                [{"id":"1","name":"上海虹桥","namePinyin":"shanghaihongqiao","namePy":"shhq","memberId":"secret"},
                 {"id":"2","name":"北京南","namePinyin":"beijingnan","namePy":"bjn"}]
                """));
        var result = call("resolve_station", Map.of("query", "shhq"));
        assertEquals("上海虹桥", result.at("/data/items/0/name").asText()); assertEquals(1, result.at("/data/items").size());
        assertFalse(result.toString().contains("memberId")); assertFalse(result.toString().contains("secret"));
    }
    @Test void templateLookupDoesNotClaimDailyOperation() throws Exception {
        when(client.get(eq(TRAINS), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("[{\"code\":\"G1\",\"type\":\"G\"},{\"code\":\"G10\"}]"));
        var result = call("lookup_train", Map.of("trainCode", "g1"));
        assertEquals(1, result.at("/data/items").size()); assertEquals("TEMPLATE_ONLY", result.at("/data/coverage").asText());
    }
    @Test void runDateStopsApplyCrossDayOffsetAndSort() throws Exception {
        when(client.get(eq(STOPS), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("""
                [{"index":2,"name":"长沙","inTime":"02:00:00","arrivalDayOffset":2},
                 {"index":1,"name":"武昌","outTime":"23:30:00","departureDayOffset":1}]
                """));
        var result = call("get_train_stops", Map.of("runDate", "2030-01-01", "trainCode", "D1"));
        assertEquals("2030-01-02T23:30+08:00", result.at("/data/items/0/departureDateTime").asText());
        assertEquals("2030-01-03T02:00+08:00", result.at("/data/items/1/arrivalDateTime").asText());
        verify(client).get(STOPS, Map.of("date", "2030-01-01", "trainCode", "D1"), null, grant);
    }
    @Test void directUsesBoardingDateButPreservesRunDateAndExactCents() throws Exception {
        String date = LocalDate.now(ZoneId.of("Asia/Shanghai")).plusDays(2).toString();
        String run = LocalDate.parse(date).minusDays(1).toString();
        when(client.get(eq(DIRECT), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("""
                {"total":1,"list":[{"id":"9007199254740993","date":"%s","departureDate":"%s","arrivalDate":"%s",
                "trainCode":"D1","startTime":"01:00:00","endTime":"03:00:00","edz":2,"edzPrice":123.45}]}
                """.formatted(run, date, date)));
        var result = call("search_direct", Map.of("date", date, "start", "武昌", "end", "长沙", "seatType", "2", "passengers", 2));
        assertEquals("9007199254740993", result.at("/data/items/0/ticketId").asText());
        assertEquals(run, result.at("/data/items/0/runDate").asText());
        assertEquals(24690, result.at("/data/items/0/offers/0/totalPriceCents").asInt());
        assertTrue(result.at("/data/items/0/offers/0/canAccommodate").asBoolean());
        assertTrue(result.at("/data/inventoryUpdatedAt").isNull());
        verify(client).get(eq(DIRECT), argThat(q -> date.equals(q.get("date"))), isNull(), eq(grant));
    }
    @Test void boundedFilteringReportsContinuationWithoutClaimingSoldOut() throws Exception {
        when(client.get(eq(DIRECT), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("""
                {"total":200,"list":[{"id":"1","date":"2000-01-01","startTime":"10:00:00"}]}
                """));
        var result = call("search_direct", Map.of("date", "2000-01-01", "start", "甲", "end", "乙"));
        assertEquals("NO_MATCHES", result.path("status").asText()); assertTrue(result.at("/data/hasMore").asBoolean());
        assertEquals(4, result.at("/data/nextPage").asInt()); assertEquals(3, result.at("/data/pagesScanned").asInt());
        assertEquals("CHECK_SEARCH_SCOPE", result.path("nextAction").asText()); verify(client, times(3)).get(eq(DIRECT), anyMap(), isNull(), eq(grant));
    }
    @Test void passengerIdentityIsMaskedAndReferencesBoundToMember() throws Exception {
        when(client.get(eq(PASSENGERS), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("""
                {"total":1,"list":[{"id":"123","memberId":"1","name":"张三","idCard":"123456789012345678","type":"1"}]}
                """));
        var result = call("list_my_passengers", Map.of()); String encoded = result.at("/data/items/0/passengerRef").asText();
        assertEquals("123", refs.decode(grant, "passenger", encoded));
        assertEquals("张**", result.at("/data/items/0/label").asText()); assertFalse(result.toString().contains("张三"));
        assertFalse(result.toString().contains("123456789012345678")); assertFalse(result.toString().contains("memberId"));
        assertThrows(ToolFailure.class, () -> refs.decode(grant("2", grant.scopes()), "passenger", encoded));
        assertThrows(ToolFailure.class, () -> refs.decode(grant, "order", encoded));
    }
    @Test void journeysPreserveLegsPricesAndStandingQueryOnlyFlag() throws Exception {
        when(client.get(eq(JOURNEYS), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("""
                {"items":[{"id":"journey","departureDateTime":"2030-01-01T23:00","arrivalDateTime":"2030-01-02T01:00",
                "durationMinutes":120,"transferCount":0,"price":12.34,"legs":[{"ticketId":"9007199254740993","runDate":"2030-01-01",
                "trainCode":"D1","start":"甲","end":"乙","selectedSeatType":"WZ","offers":[{"code":"WZ","name":"无座","remaining":2,"price":12.34}]}]}],
                "hasMore":false,"searchEnd":"2030-01-04T00:00","inventoryUpdatedAt":"2030-01-01T00:00:00Z","elapsedMillis":2}
                """));
        var result = call("search_journeys", Map.of("date", "2030-01-01", "start", "甲", "end", "乙", "passengers", 2));
        assertEquals(2468, result.at("/data/items/0/totalPriceCents").asInt());
        assertEquals("2030-01-01T23:00+08:00", result.at("/data/items/0/departureDateTime").asText());
        assertFalse(result.at("/data/items/0/legs/0/offers/0/bookingSupported").asBoolean());
        assertEquals("9007199254740993", result.at("/data/items/0/legs/0/ticketId").asText());
        assertEquals("RECOMMENDATIONS_ONLY", result.at("/data/coverage").asText()); assertFalse(result.at("/data/jointReservation").asBoolean());
    }
    @Test void ticketsDoNotInventOrderAssociationOrExposeRawPassenger() throws Exception {
        when(client.get(eq(TICKETS), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("""
                {"total":1,"list":[{"id":"123","memberId":"1","passengerId":"5","passengerName":"李四","trainDate":"2030-01-01"}]}
                """));
        var result = call("list_my_tickets", Map.of());
        assertEquals("UNAVAILABLE", result.at("/data/items/0/orderAssociation").asText()); assertFalse(result.toString().contains("李四"));
        assertFalse(result.toString().contains("passengerId"));
    }
    @ParameterizedTest @CsvSource({"-1,ISSUED,true", "-2,FAILED,true", "-3,NO_STOCK,true", "-4,CANCELED,true", "0,WAITING_OR_PROCESSING,false", "3,WAITING,false", "-8,UNKNOWN,false"})
    void queueStateDoesNotConflateZeroWithSuccess(int count, String state, boolean terminal) {
        when(client.get(eq(QUEUE), anyMap(), eq("991"), eq(grant))).thenReturn(JSON.valueToTree(count));
        var result = call("get_queue_progress", Map.of("orderRef", refs.encode(grant, "order", "991")));
        assertEquals(state, result.at("/data/businessState").asText()); assertEquals(terminal, result.at("/data/terminal").asBoolean());
        assertFalse(result.at("/data/safeToRebook").asBoolean());
    }
    @Test void cannotReadAValidReferenceOutsideDelegatedOrderSet() {
        var result = call("get_queue_progress", Map.of("orderRef", refs.encode(grant, "order", "992")));
        assertEquals("RESOURCE_NOT_ALLOWED", result.at("/data/code").asText()); verifyNoInteractions(client);
    }
    @Test void admissionAcceptanceIsNotIssuance() throws Exception {
        when(client.get(eq(ADMISSION), anyMap(), anyString(), eq(grant))).thenReturn(JSON.readTree("{\"status\":\"ACCEPTED\",\"orderId\":\"991\",\"message\":\"private-debug-message\"}"));
        var result = call("get_admission_status", Map.of("requestRef", refs.encode(grant, "admission", "a".repeat(64))));
        assertFalse(result.at("/data/orderTerminal").asBoolean()); assertFalse(result.toString().contains("private-debug-message"));
        assertEquals("991/" + "a".repeat(64), refs.decode(grant, "admitted-order", result.at("/data/orderRef").asText()));
        when(client.get(eq(QUEUE), anyMap(), eq("991"), eq(grant))).thenReturn(JSON.valueToTree(0));
        assertEquals("WAITING_OR_PROCESSING", call("get_queue_progress", Map.of("orderRef", result.at("/data/orderRef").asText())).at("/data/businessState").asText());
    }
    @Test void hiddenToolAndDisabledQueueAreDeniedOnDirectCall() {
        grant = grant("1", Set.of("rail:read"));
        assertEquals("TOOL_NOT_ALLOWED", call("list_my_passengers", Map.of()).at("/data/code").asText());
        assertEquals("TOOL_NOT_ALLOWED", call("submit_booking", Map.of()).at("/data/code").asText());
        assertEquals(9, catalog.visible(grant).size());
        assertFalse(new ToolCatalog(properties(false)).visible(grant("1", Set.of("admission:read"))).stream().anyMatch(t -> t.name().equals("get_admission_status")));
        verifyNoInteractions(client);
    }
    @Test void invalidInputsNeverReachBusiness() {
        for (var input : java.util.List.of(Map.<String, Object>of("page", 0), Map.<String, Object>of("size", 51),
                Map.<String, Object>of("memberId", "2"), Map.<String, Object>of("page", 1.2))) {
            assertEquals("INVALID_ARGUMENT", call("list_my_passengers", input).at("/data/code").asText());
        }
        assertEquals("ERROR", call("get_train_stops", Map.of("runDate", "2030-02-30", "trainCode", "G1")).path("status").asText());
        verifyNoInteractions(client);
    }
    @Test void malformedPageIsDependencyFailureNotEmptyInventory() throws Exception {
        when(client.get(eq(PASSENGERS), anyMap(), isNull(), eq(grant))).thenReturn(JSON.readTree("{\"total\":1}"));
        assertEquals("UPSTREAM_INVALID_RESPONSE", call("list_my_passengers", Map.of()).at("/data/code").asText());
    }
    @Test void exceptionDetailsNeverEnterToolResult() {
        when(client.get(eq(STATIONS), anyMap(), isNull(), eq(grant))).thenThrow(new IllegalStateException("mysql-password-and-private-token"));
        var result = call("resolve_station", Map.of("query", "北京"));
        assertEquals("INTERNAL_ERROR", result.at("/data/code").asText()); assertFalse(result.toString().contains("mysql-password"));
    }
}
