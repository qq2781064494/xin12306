package com.wei.xin12306.ticketingmcp.tool;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.ticketingmcp.ToolFailure;
import com.wei.xin12306.ticketingmcp.client.TicketingClient;
import com.wei.xin12306.ticketingmcp.security.Delegation;
import com.wei.xin12306.ticketingmcp.security.ReferenceCodec;
import io.modelcontextprotocol.spec.McpSchema;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.time.*;
import java.util.*;
import java.util.function.Function;

import static com.wei.xin12306.ticketingmcp.client.TicketingClient.Operation.*;

/** 只做边界校验、固定接口调用和结果投影；扣库存、选座、受理与出票仍归票务服务。 */
@Service
public class TicketingTools {
    private static final Logger LOG = LoggerFactory.getLogger(TicketingTools.class);
    private static final ZoneId SHANGHAI = ZoneId.of("Asia/Shanghai");
    private static final String[] SEATS = {"ydz", "edz", "rw", "yw", "yz"};
    private final TicketingClient client;
    private final ToolCatalog catalog;
    private final ReferenceCodec refs;
    private final ObjectMapper mapper;
    private final AvailabilityTools availability;
    private final BookingTools bookings;
    public TicketingTools(TicketingClient client, ToolCatalog catalog, ReferenceCodec refs, ObjectMapper mapper) {
        this.client = client; this.catalog = catalog; this.refs = refs; this.mapper = mapper;
        this.availability = new AvailabilityTools(client, refs, mapper);
        this.bookings = new BookingTools(client, refs, availability);
    }
    public McpSchema.CallToolResult call(String name, Map<String, Object> arguments, Delegation grant) {
        String trace = UUID.randomUUID().toString();
        long started = System.nanoTime();
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("schemaVersion", "1.0"); result.put("traceId", trace);
        result.put("observedAt", Instant.now().toString()); result.put("sourceMode", "PROJECT_SIMULATED");
        boolean error = false;
        try {
            Map<String, Object> args = arguments == null ? Map.of() : arguments;
            catalog.validate(name, args, grant);
            Map<String, Object> data = switch (name) {
                case "resolve_station" -> stations(args, grant);
                case "lookup_train" -> trains(args, grant);
                case "get_train_stops" -> stops(args, grant);
                case "search_direct" -> direct(args, grant);
                case "search_journeys" -> journeys(args, grant);
                case "get_search_window" -> availability.window(args, grant);
                case "check_offer" -> availability.offer(args, grant);
                case "check_group_capacity" -> availability.capacity(args, grant);
                case "get_seat_options" -> availability.seatOptions(args, grant);
                case "list_my_orders" -> orders(args, grant);
                case "prepare_booking", "submit_booking", "get_booking_status", "prepare_queue_cancel", "cancel_queue" ->
                        bookings.call(name, args, grant);
                case "list_my_passengers" -> passengers(args, grant);
                case "list_my_tickets" -> tickets(args, grant);
                case "get_queue_progress" -> queue(args, grant);
                case "get_admission_status" -> admission(args, grant);
                default -> throw new ToolFailure("TOOL_NOT_ALLOWED");
            };
            result.put("status", data.get("items") instanceof List<?> items && items.isEmpty() ? "NO_MATCHES" : "OK");
            result.put("data", data); result.put("nextAction", data.getOrDefault("nextAction", "CONTINUE"));
        } catch (ToolFailure failure) {
            error = true; result.put("status", "ERROR"); result.put("data", Map.of("code", failure.code()));
            result.put("nextAction", failure.code().equals("UPSTREAM_UNAUTHORIZED") ? "REAUTHORIZE" :
                    BookingTools.NAMES.contains(name) && (failure.code().startsWith("UPSTREAM") || failure.code().startsWith("BOOKING_"))
                            ? "RECONCILE_ORIGINAL_OPERATION" : failure.code().startsWith("UPSTREAM") ? "RETRY_READ_LATER" : "CORRECT_INPUT");
        } catch (DateTimeException | ArithmeticException malformed) {
            error = true; result.put("status", "ERROR"); result.put("data", Map.of("code", "INVALID_ARGUMENT_OR_DATA")); result.put("nextAction", "CORRECT_INPUT");
        } catch (RuntimeException unexpected) {
            error = true; result.put("status", "ERROR"); result.put("data", Map.of("code", "INTERNAL_ERROR")); result.put("nextAction", "RETRY_READ_LATER");
        }
        result.put("summary", error ? "本次请求未完成，请按错误类别处理。" : BookingTools.NAMES.contains(name)
                ? "返回项目模拟票务的操作状态，受理不代表出票。" : "返回项目模拟票务的授权查询结果，余票未保留。");
        // 只记录固定工具名、流水号与耗时，绝不记录参数、访问凭据、个人资料或原始依赖错误。
        LOG.info("ticketing_mcp trace={} tool={} status={} elapsedMs={}", trace,
                catalog.definitions().stream().anyMatch(d -> d.tool().name().equals(name)) ? name : "unknown", result.get("status"),
                (System.nanoTime() - started) / 1_000_000);
        try {
            return McpSchema.CallToolResult.builder().isError(error).structuredContent(result)
                    .addTextContent(mapper.writeValueAsString(result)).build();
        } catch (java.io.IOException impossible) { throw new IllegalStateException("Cannot serialize tool result"); }
    }
    private Map<String, Object> stations(Map<String, Object> args, Delegation grant) {
        String query = text(args, "query").toLowerCase(Locale.ROOT);
        int limit = number(args, "limit", 10);
        List<JsonNode> matches = array(client.get(STATIONS, Map.of(), null, grant)).stream().filter(row ->
                List.of("name", "namePinyin", "namePy").stream().anyMatch(k -> row.path(k).asText("").toLowerCase(Locale.ROOT).contains(query)))
                .sorted(Comparator.comparingInt(row -> row.path("name").asText().equalsIgnoreCase(query) ? 0 : 1)).toList();
        return Map.of("items", matches.stream().limit(limit).map(row -> fields(row, "name", "namePinyin", "namePy")).toList(),
                "truncated", matches.size() > limit, "matchCount", matches.size(), "cityExpansionSupported", false);
    }
    private Map<String, Object> trains(Map<String, Object> args, Delegation grant) {
        String train = text(args, "trainCode");
        var matches = array(client.get(TRAINS, Map.of(), null, grant)).stream()
                .filter(row -> train.equalsIgnoreCase(row.path("code").asText())).map(row -> fields(row, "code", "type", "start", "end", "startTime", "endTime")).toList();
        return Map.of("items", matches, "coverage", "TEMPLATE_ONLY", "operatingOnRequestedDate", "UNKNOWN");
    }
    private Map<String, Object> stops(Map<String, Object> args, Delegation grant) {
        LocalDate runDate = LocalDate.parse(text(args, "runDate"));
        var rows = array(client.get(STOPS, Map.of("date", runDate.toString(), "trainCode", text(args, "trainCode").toUpperCase(Locale.ROOT)), null, grant));
        var items = rows.stream().sorted(Comparator.comparingInt(row -> row.path("index").asInt())).map(row -> {
            var out = fields(row, "index", "name", "arrivalDayOffset", "departureDayOffset");
            out.put("arrivalDateTime", stopTime(runDate, row, "inTime", "arrivalDayOffset"));
            out.put("departureDateTime", stopTime(runDate, row, "outTime", "departureDayOffset")); return out;
        }).toList();
        return Map.of("items", items, "runDate", runDate.toString());
    }
    private static String stopTime(LocalDate date, JsonNode row, String time, String offset) {
        if (row.path(time).isMissingNode() || row.path(time).isNull()) { return null; }
        return date.plusDays(row.path(offset).asInt(0)).atTime(LocalTime.parse(row.get(time).asText())).atZone(SHANGHAI).toOffsetDateTime().toString();
    }
    private Map<String, Object> direct(Map<String, Object> args, Delegation grant) {
        LocalDate date = LocalDate.parse(text(args, "date"));
        stationsDiffer(args);
        LocalTime after = args.containsKey("departureAfter") ? LocalTime.parse(text(args, "departureAfter")) : LocalTime.MIN;
        LocalTime before = args.containsKey("departureBefore") ? LocalTime.parse(text(args, "departureBefore")) : LocalTime.MAX;
        if (after.isAfter(before)) { throw new ToolFailure("INVALID_ARGUMENT"); }
        int page = number(args, "page", 1), size = number(args, "size", 10), people = number(args, "passengers", 1), scanned = 0;
        boolean more;
        var items = new ArrayList<Map<String, Object>>();
        do {
            var query = new LinkedHashMap<String, Object>();
            query.putAll(Map.of("date", date.toString(), "start", text(args, "start"), "end", text(args, "end"), "page", page, "size", size));
            if (args.containsKey("trainCode")) { query.put("trainCode", text(args, "trainCode").toUpperCase(Locale.ROOT)); }
            JsonNode response = client.get(DIRECT, query, null, grant);
            var rows = pageRows(response);
            for (var row : rows) {
                String departureDate = row.path("departureDate").asText(row.path("date").asText());
                String departureTime = required(row, "startTime");
                LocalDateTime departure = LocalDate.parse(departureDate).atTime(LocalTime.parse(departureTime));
                if (departure.atZone(SHANGHAI).toInstant().isBefore(Instant.now()) || departure.toLocalTime().isBefore(after) || departure.toLocalTime().isAfter(before)) { continue; }
                var offers = offers(row, people);
                if (args.containsKey("seatType")) { offers = offers.stream().filter(o -> o.get("seatType").equals(args.get("seatType"))).toList(); }
                // 无余量或缺价格的记录仍可展示；显式 canAccommodate/quotable 防止误称可订。
                var out = fields(row, "trainCode", "start", "end", "startIndex", "endIndex");
                out.put("ticketId", required(row, "id")); out.put("runDate", required(row, "date"));
                out.put("departureDateTime", departure.atZone(SHANGHAI).toOffsetDateTime().toString());
                String arrivalDate = row.path("arrivalDate").asText("");
                out.put("arrivalDateTime", arrivalDate.isBlank() ? null : LocalDate.parse(arrivalDate)
                        .atTime(LocalTime.parse(required(row, "endTime"))).atZone(SHANGHAI).toOffsetDateTime().toString());
                availability.bind(out, offers, people, grant);
                out.put("offers", offers); out.put("inventoryUpdatedAt", null); items.add(out);
            }
            more = (long) page * size < response.path("total").asLong();
            page++; scanned++;
        } while (more && items.isEmpty() && scanned < 3);
        var result = new LinkedHashMap<String, Object>(); result.put("items", items); result.put("hasMore", more);
        result.put("nextPage", more ? page : null); result.put("pagesScanned", scanned); result.put("coverage", "SEARCHED_PAGES_ONLY");
        result.put("inventoryUpdatedAt", null); result.put("nextAction", items.isEmpty() ? "CHECK_SEARCH_SCOPE" : "RECHECK_BEFORE_BOOKING"); return result;
    }
    private static List<Map<String, Object>> offers(JsonNode row, int people) {
        var result = new ArrayList<Map<String, Object>>();
        for (int i = 0; i < SEATS.length; i++) {
            var remaining = row.path(SEATS[i]); var price = row.path(SEATS[i] + "Price");
            var offer = new LinkedHashMap<String, Object>(); offer.put("seatType", Integer.toString(i + 1));
            offer.put("remaining", remaining.isIntegralNumber() ? Math.max(0, remaining.intValue()) : null);
            Long cents = cents(price); offer.put("unitPriceCents", cents); offer.put("currency", "CNY"); offer.put("quantity", people);
            offer.put("totalPriceCents", cents == null ? null : Math.multiplyExact(cents, people));
            offer.put("canAccommodate", remaining.isIntegralNumber() && remaining.intValue() >= people);
            offer.put("quotable", cents != null && cents > 0); result.add(offer);
        }
        return result;
    }
    private Map<String, Object> journeys(Map<String, Object> args, Delegation grant) {
        LocalDate.parse(text(args, "date")); stationsDiffer(args);
        var query = new LinkedHashMap<String, Object>(args);
        query.putIfAbsent("passengers", 1); query.putIfAbsent("limit", 20);
        query.putIfAbsent("trainCategory", "ALL"); query.putIfAbsent("seatPolicy", "SEATED_ONLY");
        JsonNode response = client.get(JOURNEYS, query, null, grant);
        var items = new ArrayList<Map<String, Object>>();
        for (var journey : array(response.path("items"))) {
            var out = fields(journey, "id", "durationMinutes", "transferCount");
            out.put("departureDateTime", withZone(required(journey, "departureDateTime")));
            out.put("arrivalDateTime", withZone(required(journey, "arrivalDateTime")));
            Long cents = cents(journey.path("price")); out.put("unitPriceCents", cents); out.put("currency", "CNY");
            out.put("totalPriceCents", cents == null ? null : Math.multiplyExact(cents, number(args, "passengers", 1)));
            var legs = new ArrayList<Map<String, Object>>();
            for (var leg : array(journey.path("legs"))) {
                var projection = fields(leg, "ticketId", "runDate", "trainCode", "trainType", "start", "end", "startIndex", "endIndex",
                        "departureDate", "arrivalDate", "startTime", "endTime", "durationMinutes", "waitMinutes", "selectedSeatType");
                var legOffers = new ArrayList<Map<String, Object>>();
                for (var offer : array(leg.path("offers"))) {
                    var option = fields(offer, "code", "name", "remaining"); option.put("unitPriceCents", cents(offer.path("price")));
                    option.put("currency", "CNY"); option.put("bookingSupported", !"WZ".equals(offer.path("code").asText())); legOffers.add(option);
                }
                availability.bind(projection, legOffers, number(args, "passengers", 1), grant);
                projection.put("offers", legOffers); legs.add(projection);
            }
            out.put("legs", legs); items.add(out);
        }
        var result = fields(response, "hasMore", "searchEnd", "inventoryUpdatedAt", "elapsedMillis");
        if (result.get("searchEnd") instanceof String end) { result.put("searchEnd", withZone(end)); }
        result.put("items", items); result.put("coverage", "RECOMMENDATIONS_ONLY"); result.put("jointReservation", false);
        result.put("nextAction", "RECHECK_BEFORE_BOOKING"); return result;
    }
    private Map<String, Object> passengers(Map<String, Object> args, Delegation grant) {
        JsonNode response = client.get(PASSENGERS, pagination(args), null, grant);
        return page(response, row -> {
            var out = new LinkedHashMap<String, Object>(); out.put("passengerRef", refs.encode(grant, "passenger", required(row, "id")));
            out.put("label", masked(row.path("name").asText(""))); out.put("type", row.path("type").asText(""));
            return out;
        });
    }
    private Map<String, Object> tickets(Map<String, Object> args, Delegation grant) {
        JsonNode response = client.get(TICKETS, pagination(args), null, grant);
        return page(response, row -> {
            var out = fields(row, "trainCode", "startStation", "endStation", "startTime", "endTime", "departureDate", "arrivalDate", "seatType");
            out.put("ticketRef", refs.encode(grant, "ticket", required(row, "id"))); out.put("runDate", row.path("trainDate").asText(null));
            out.put("passengerLabel", masked(row.path("passengerName").asText(""))); out.put("businessState", "ISSUED");
            out.put("orderAssociation", "UNAVAILABLE"); return out;
        });
    }
    private Map<String, Object> orders(Map<String, Object> args, Delegation grant) {
        var query = new LinkedHashMap<>(pagination(args));
        for (String key : List.of("fromDate", "toDate")) {
            if (args.containsKey(key)) { query.put(key, LocalDate.parse(text(args, key)).toString()); }
        }
        if (query.containsKey("fromDate") && query.containsKey("toDate")
                && text(query, "fromDate").compareTo(text(query, "toDate")) > 0) {
            throw new ToolFailure("INVALID_ARGUMENT");
        }
        if (args.containsKey("trainCode")) { query.put("trainCode", text(args, "trainCode").toUpperCase(Locale.ROOT)); }
        if (args.containsKey("status")) { query.put("status", args.get("status")); }
        JsonNode source = client.get(MY_ORDERS, query, null, grant);
        var result = new LinkedHashMap<>(page(source, row -> {
            String order = required(row, "orderId");
            String state = required(row, "orderState");
            if (!order.matches("[1-9][0-9]{0,18}") || !Set.of("WAITING", "PROCESSING", "ISSUING", "ISSUED",
                    "FAILED", "NO_STOCK", "CANCELED", "NEEDS_REVIEW").contains(state)) {
                throw new ToolFailure("UPSTREAM_INVALID_RESPONSE");
            }
            var item = fields(row, "runDate", "trainCode", "start", "end", "departureDateTime",
                    "arrivalDateTime", "createdAt", "orderState");
            item.put("orderRef", refs.historyOrder(grant, order));
            item.put("cancelEligible", "WAITING".equals(state) && row.path("cancelEligible").asBoolean(false));
            return item;
        }));
        result.put("checkedAt", Instant.now().toString());
        result.put("coverage", "PERSISTED_ORDERS_ONLY");
        return result;
    }
    private Map<String, Object> queue(Map<String, Object> args, Delegation grant) {
        String id;
        try {
            id = refs.decode(grant, "order", text(args, "orderRef"));
            if (!grant.orderIds().contains(id)) { throw new ToolFailure("RESOURCE_NOT_ALLOWED"); }
        } catch (ToolFailure failure) {
            if (!"INVALID_REFERENCE".equals(failure.code()) || !catalog.allowed("get_admission_status", grant)) { throw failure; }
            // 请求委托可以跟踪它后来形成的订单；每次回读权威关联，不扩大到本人其他订单。
            String binding = refs.decode(grant, "admitted-order", text(args, "orderRef"));
            String[] parts = binding.split("/", -1);
            if (parts.length != 2 || !grant.requestIds().contains(parts[1])) { throw new ToolFailure("RESOURCE_NOT_ALLOWED"); }
            JsonNode admission = client.get(ADMISSION, Map.of(), parts[1], grant);
            if (!"ACCEPTED".equals(admission.path("status").asText()) || !parts[0].equals(admission.path("orderId").asText())) {
                throw new ToolFailure("RESOURCE_NOT_ALLOWED");
            }
            id = parts[0];
        }
        JsonNode response = client.get(QUEUE, Map.of(), id, grant);
        if (!response.isIntegralNumber()) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
        int count = response.intValue();
        String state = switch (count) { case -1 -> "ISSUED"; case -2 -> "FAILED"; case -3 -> "NO_STOCK"; case -4 -> "CANCELED"; case 0 -> "WAITING_OR_PROCESSING"; default -> count > 0 ? "WAITING" : "UNKNOWN"; };
        var result = new LinkedHashMap<String, Object>(); result.put("orderRef", text(args, "orderRef")); result.put("businessState", state);
        result.put("aheadCount", count >= 0 ? count : null); result.put("terminal", count >= -4 && count <= -1);
        result.put("safeToRebook", false); result.put("nextAction", count >= 0 ? "TRACK_ORIGINAL_ORDER" : "RECONCILE_RESULT"); return result;
    }
    private Map<String, Object> admission(Map<String, Object> args, Delegation grant) {
        String id = refs.decode(grant, "admission", text(args, "requestRef"));
        if (!grant.requestIds().contains(id)) { throw new ToolFailure("RESOURCE_NOT_ALLOWED"); }
        JsonNode response = client.get(ADMISSION, Map.of(), id, grant);
        String state = required(response, "status");
        if (!Set.of("ACCEPTED", "REJECTED", "PENDING_OR_UNKNOWN").contains(state)) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
        var result = new LinkedHashMap<String, Object>(); result.put("requestRef", text(args, "requestRef")); result.put("businessState", state);
        result.put("admissionTerminal", !state.equals("PENDING_OR_UNKNOWN")); result.put("orderTerminal", false);
        if (state.equals("ACCEPTED") && !response.path("orderId").asText("").matches("[1-9][0-9]{0,18}")) {
            throw new ToolFailure("UPSTREAM_INVALID_RESPONSE");
        }
        result.put("orderRef", !state.equals("ACCEPTED") ? null : refs.encode(grant, "admitted-order", response.get("orderId").asText() + "/" + id));
        result.put("nextAction", "TRACK_ORIGINAL_ORDER"); return result;
    }
    private static Map<String, Object> pagination(Map<String, Object> args) { return Map.of("page", number(args, "page", 1), "size", number(args, "size", 10)); }
    private Map<String, Object> page(JsonNode response, Function<JsonNode, Map<String, Object>> project) {
        return Map.of("total", response.path("total").longValue(), "items", pageRows(response).stream().map(project).toList());
    }
    private static List<JsonNode> pageRows(JsonNode response) {
        if (!response.isObject() || !response.path("total").isIntegralNumber() || response.path("total").asLong() < 0) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
        return array(response.path("list"));
    }
    private static List<JsonNode> array(JsonNode node) {
        if (!node.isArray()) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
        var result = new ArrayList<JsonNode>(); node.forEach(result::add); return result;
    }
    private Map<String, Object> fields(JsonNode row, String... keys) {
        if (!row.isObject()) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
        var out = new LinkedHashMap<String, Object>();
        for (String key : keys) { out.put(key, row.hasNonNull(key) ? mapper.convertValue(row.get(key), Object.class) : null); }
        return out;
    }
    private static Long cents(JsonNode price) {
        if (!price.isNumber()) { return null; }
        BigDecimal value = price.decimalValue(); if (value.signum() < 0) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
        return value.movePointRight(2).longValueExact();
    }
    private static String withZone(String timestamp) {
        try { return OffsetDateTime.parse(timestamp).toString(); }
        catch (java.time.format.DateTimeParseException local) { return LocalDateTime.parse(timestamp).atZone(SHANGHAI).toOffsetDateTime().toString(); }
    }
    private static String masked(String name) { return name.isBlank() ? "***" : name.substring(0, 1) + "**"; }
    private static String text(Map<String, Object> args, String key) { return (String) args.get(key); }
    private static int number(Map<String, Object> args, String key, int fallback) { return args.containsKey(key) ? ((Number) args.get(key)).intValue() : fallback; }
    private static String required(JsonNode row, String key) {
        if (!row.hasNonNull(key) || row.path(key).asText().isBlank()) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
        return row.get(key).asText();
    }
    private static void stationsDiffer(Map<String, Object> args) {
        if (text(args, "start").equals(text(args, "end"))) { throw new ToolFailure("INVALID_ARGUMENT"); }
    }
}
