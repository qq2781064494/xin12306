package com.wei.xin12306.ticketingmcp.tool;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.ticketingmcp.ToolFailure;
import com.wei.xin12306.ticketingmcp.client.TicketingClient;
import com.wei.xin12306.ticketingmcp.security.Delegation;
import com.wei.xin12306.ticketingmcp.security.ReferenceCodec;

import java.io.IOException;
import java.time.*;
import java.util.*;

/** 搜索时签发有时限的候选。客户端只传引用，不允许重写站序、金额、席别或人数。 */
final class AvailabilityTools {
    private static final ZoneId ZONE = ZoneId.of("Asia/Shanghai");
    private final TicketingClient client;
    private final ReferenceCodec refs;
    private final ObjectMapper mapper;

    AvailabilityTools(TicketingClient client, ReferenceCodec refs, ObjectMapper mapper) {
        this.client = client;
        this.refs = refs;
        this.mapper = mapper;
    }

    record Binding(String ticketId, String runDate, String trainCode, String start, String end,
                           int startIndex, int endIndex, String departureDateTime, String arrivalDateTime,
                           String seatType, int quantity, long unitPriceCents) {
        Map<String, Object> demand() {
            // 即使请求人代表整个组合，也只向下游传公开区间 ID 和匿名需求。
            return Map.of("ticketId", ticketId, "seatType", seatType, "quantity", quantity);
        }

        boolean matches(JsonNode row) {
            return ticketId.equals(row.path("ticketId").asText()) && runDate.equals(row.path("runDate").asText())
                    && trainCode.equals(row.path("trainCode").asText()) && start.equals(row.path("start").asText())
                    && end.equals(row.path("end").asText()) && startIndex == row.path("startIndex").asInt()
                    && endIndex == row.path("endIndex").asInt() && seatType.equals(row.path("seatType").asText())
                    && departureDateTime.equals(row.path("departureDateTime").asText())
                    && arrivalDateTime.equals(row.path("arrivalDateTime").asText());
        }
    }
    private record Quote(Binding offer, long until) { }

    Binding confirmedQuote(String ref, Delegation grant) {
        Quote quote = parse(refs.decode(grant, "quote", ref), Quote.class);
        if (quote.until <= Instant.now().getEpochSecond()) { throw new ToolFailure("QUOTE_EXPIRED"); }
        if (quote.offer.quantity != 1 || "WZ".equals(quote.offer.seatType)) { throw new ToolFailure("INVALID_ARGUMENT"); }
        return quote.offer;
    }

    void bind(Map<String, Object> leg, List<Map<String, Object>> offers, int people, Delegation grant) {
        // 旧记录缺失日期或站序时只能展示，不能签发可复核引用。
        if (!(leg.get("startIndex") instanceof Number from) || !(leg.get("endIndex") instanceof Number to)
                || from.intValue() < 1 || from.intValue() >= to.intValue() || to.intValue() > 512
                || leg.get("start") == null || leg.get("end") == null || leg.get("runDate") == null
                || leg.get("trainCode") == null || leg.get("ticketId") == null) { return; }
        String id = leg.get("ticketId").toString();
        if (!id.matches("[1-9][0-9]{0,18}")) { return; }
        String departure = at(leg, "departure", "startTime"), arrival = at(leg, "arrival", "endTime");
        if (departure == null || arrival == null) { return; }
        for (var seat : offers) {
            if (!(seat.get("unitPriceCents") instanceof Long amount) || amount <= 0) { continue; }
            String code = String.valueOf(seat.getOrDefault("seatType", seat.get("code")));
            if (!code.matches("[1-5]|WZ")) { continue; }
            var binding = new Binding(id, leg.get("runDate").toString(), leg.get("trainCode").toString(),
                    leg.get("start").toString(), leg.get("end").toString(), from.intValue(), to.intValue(),
                    departure, arrival, code, people, amount);
            String payload = json(binding);
            seat.put("offerRef", refs.encode(grant, "offer", payload));
            if (!"WZ".equals(code)) { seat.put("capacityRef", refs.encodeCapacity(grant, payload)); }
        }
    }

    private static String at(Map<String, Object> leg, String part, String time) {
        Object dateTime = leg.get(part + "DateTime");
        if (dateTime != null) { return OffsetDateTime.parse(dateTime.toString()).toString(); }
        Object day = leg.get(part + "Date"), clock = leg.get(time);
        if (day == null || clock == null) { return null; }
        return LocalDate.parse(day.toString()).atTime(LocalTime.parse(clock.toString())).atZone(ZONE)
                .toOffsetDateTime().toString();
    }

    Map<String, Object> window(Map<String, Object> args, Delegation grant) {
        if (args.containsKey("start") != args.containsKey("end")
                || args.containsKey("start") && args.get("start").equals(args.get("end"))) {
            throw new ToolFailure("INVALID_ARGUMENT");
        }
        LocalDate.parse((String) args.get("date"));
        var query = new LinkedHashMap<>(args);
        query.computeIfPresent("trainCode", (k, v) -> v.toString().toUpperCase(Locale.ROOT));
        var data = client.get(TicketingClient.Operation.WINDOW, query, null, grant);
        String status = data.path("status").asText();
        if (!Set.of("READY", "OUTSIDE_WINDOW", "PENDING_GENERATION", "NOT_COVERED", "UNKNOWN").contains(status)) {
            throw invalid();
        }
        var out = new LinkedHashMap<String, Object>();
        out.put("status", status);
        for (String key : List.of("businessDate", "windowStart", "windowEnd", "generatedStart", "generatedEnd")) {
            String day = data.path(key).asText(null);
            if (day == null && !key.startsWith("generated")) { throw invalid(); }
            out.put(key, day == null ? null : LocalDate.parse(day).toString());
        }
        for (String key : List.of("lastGeneratedAt", "nextCheckAt")) {
            String value = data.path(key).asText(null);
            out.put(key, value == null ? null : OffsetDateTime.parse(value).toString());
        }
        out.put("nextAction", "READY".equals(status) ? "SEARCH" : out.get("nextCheckAt") == null
                ? "CHECK_SEARCH_SCOPE" : "WAIT_FOR_WINDOW");
        return out;
    }

    Map<String, Object> offer(Map<String, Object> args, Delegation grant) {
        Binding selected;
        try {
            selected = parse(refs.decode(grant, "offer", (String) args.get("offerRef")), Binding.class);
            if (args.containsKey("quoteRef")) {
                Quote previous = parse(refs.decode(grant, "quote", (String) args.get("quoteRef")), Quote.class);
                if (!selected.equals(previous.offer)) { throw new ToolFailure("INVALID_REFERENCE"); }
                if (previous.until <= Instant.now().getEpochSecond()) { return expired(); }
            }
        } catch (ToolFailure failure) {
            if ("REFERENCE_EXPIRED".equals(failure.code())) { return expired(); }
            throw failure;
        }
        if ("WZ".equals(selected.seatType)) { return Map.of("status", "QUERY_ONLY", "reserved", false); }
        JsonNode check = check(List.of(List.of(selected)), grant).get(0);
        var result = new LinkedHashMap<>(readBinding(selected));
        String state = assess(check, List.of(selected));
        String status = switch (state) {
            case "FEASIBLE_AT_CHECK" -> "AVAILABLE";
            case "INFEASIBLE" -> "DEPARTED".equals(check.path("reason").asText()) ? "EXPIRED" : "INSUFFICIENT";
            case "SCHEDULE_CHANGED", "PRICE_CHANGED" -> state;
            default -> "UNKNOWN";
        };
        var fact = check.path("facts").path(0);
        if (selected.matches(fact)) {
            result.put("remaining", fact.path("remaining").intValue());
            result.put("unitPriceCents", fact.path("unitPriceCents").longValue());
            result.put("totalPriceCents", Math.multiplyExact(fact.path("unitPriceCents").longValue(), selected.quantity));
        }
        result.put("currency", "CNY");
        result.put("reserved", false);
        result.put("status", status);
        result.put("checkedAt", Instant.now().toString());
        result.put("nextAction", "AVAILABLE".equals(status) ? "REVIEW_QUOTE" : "RECHECK_BEFORE_BOOKING");
        if ("AVAILABLE".equals(status)) {
            // 60 秒只限制复用旧报价的时间，不能当作库存锁定。不可超过发车时间或委托到期时间。
            long until = Math.min(Instant.now().plusSeconds(60).getEpochSecond(),
                    Math.min(grant.expiresAt().getEpochSecond(), OffsetDateTime.parse(selected.departureDateTime).toEpochSecond()));
            if (until <= Instant.now().getEpochSecond()) { return expired(); }
            result.put("quoteRef", refs.encode(grant, "quote", json(new Quote(selected, until))));
            result.put("expiresAt", Instant.ofEpochSecond(until).toString());
        }
        return result;
    }

    private static Map<String, Object> expired() {
        return Map.of("status", "EXPIRED", "reserved", false, "nextAction", "RECHECK_BEFORE_BOOKING");
    }

    Map<String, Object> seatOptions(Map<String, Object> args, Delegation grant) {
        Binding binding;
        try {
            binding = parse(refs.decode(grant, "offer", (String) args.get("offerRef")), Binding.class);
        } catch (ToolFailure failure) {
            if ("REFERENCE_EXPIRED".equals(failure.code())) { return expired(); }
            throw failure;
        }
        if (args.containsKey("seatType") && !binding.seatType.equals(args.get("seatType"))
                || args.containsKey("passengers") && binding.quantity != ((Number) args.get("passengers")).intValue()) {
            throw new ToolFailure("INVALID_ARGUMENT");
        }
        if ("WZ".equals(binding.seatType)) {
            return Map.of("status", "QUERY_ONLY", "automaticAvailable", false, "reserved", false);
        }
        var data = client.get(TicketingClient.Operation.SEAT_OPTIONS, binding.demand(), null, grant);
        var status = assess(data.path("check"), List.of(binding));
        boolean available = "FEASIBLE_AT_CHECK".equals(status)
                && OffsetDateTime.parse(binding.departureDateTime).toInstant().isAfter(Instant.now());
        var columns = new ArrayList<String>();
        if (available) {
            if (!data.path("relativeColumns").isArray()) { throw invalid(); }
            for (var column : data.path("relativeColumns")) {
                if (!column.asText().matches("[ABCDF]")) { throw invalid(); }
                columns.add(column.asText());
            }
        }
        String reason = data.path("reason").asText();
        if (!Set.of("NOT_AVAILABLE", "BERTH_AUTO_ONLY", "WEB_AUTO_ONLY", "BELOW_WEB_THRESHOLD",
                "RELATIVE_LAYOUT").contains(reason)) { throw invalid(); }
        // 相对行列只能用作偏好说明。即使普通网页可展示选座，MCP 购买意图仍只支持自动分配。
        return Map.of("status", !available && "FEASIBLE_AT_CHECK".equals(status) ? "EXPIRED" : status,
                "seatType", binding.seatType, "quantity", binding.quantity, "relativeColumns", columns,
                "relativeRows", columns.isEmpty() ? List.of() : List.of(1, 2), "automaticAvailable", available,
                "webPreferenceAllowed", available && data.path("webPreferenceAllowed").asBoolean(false),
                "mcpAutomaticOnly", true, "reason", reason, "reserved", false);
    }

    private Map<String, Object> readBinding(Binding binding) {
        return mapper.convertValue(binding, new com.fasterxml.jackson.core.type.TypeReference<>() { });
    }

    Map<String, Object> capacity(Map<String, Object> args, Delegation grant) {
        var groups = new LinkedHashMap<String, List<Binding>>();
        for (JsonNode item : mapper.valueToTree(args).path("combinations")) {
            String id = item.path("combinationId").asText();
            var demands = new LinkedHashMap<String, Binding>();
            for (JsonNode row : item.path("demands")) {
                Binding demand = parse(refs.decodeCapacity(row.path("capacityRef").asText()), Binding.class);
                Binding previous = demands.putIfAbsent(row.path("demandRef").asText(), demand);
                if (previous != null && !previous.equals(demand)) { throw new ToolFailure("INVALID_ARGUMENT"); }
            }
            if (groups.containsKey(id) || demands.values().stream().mapToInt(Binding::quantity).sum() > 10) {
                throw new ToolFailure("INVALID_ARGUMENT");
            }
            groups.put(id, List.copyOf(demands.values()));
        }
        var checked = check(groups.values(), grant);
        var items = new ArrayList<Map<String, Object>>();
        for (var entry : groups.entrySet()) {
            JsonNode row = checked.get(items.size());
            var result = new LinkedHashMap<String, Object>();
            String status = assess(row, entry.getValue());
            boolean changed = status.endsWith("_CHANGED");
            result.put("combinationId", entry.getKey());
            result.put("demandCount", entry.getValue().stream().mapToInt(Binding::quantity).sum());
            result.put("status", changed ? "UNVERIFIED" : status);
            result.put("reason", changed ? status : row.path("reason").asText());
            for (String field : List.of("conflictFrom", "conflictTo")) {
                result.put(field, row.path(field).isInt() ? row.get(field).intValue() : null);
            }
            items.add(result);
        }
        return Map.of("items", items, "checkedAt", Instant.now().toString(), "reserved", false);
    }

    private JsonNode check(Collection<List<Binding>> groups, Delegation grant) {
        var body = groups.stream().map(g -> Map.of("demands", g.stream().map(Binding::demand).toList())).toList();
        var checked = client.availability(Map.of("combinations", body), grant);
        if (!checked.isArray() || checked.size() != body.size()) { throw invalid(); }
        return checked;
    }

    private static String assess(JsonNode check, List<Binding> expected) {
        String status = check.path("status").asText();
        String reason = check.path("reason").asText();
        if (!Set.of("FEASIBLE_AT_CHECK", "INFEASIBLE", "UNVERIFIED").contains(status)
                || !reason.matches("[A-Z_]{1,40}")) { throw invalid(); }
        if ("UNVERIFIED".equals(status)) { return status; }
        if ("INFEASIBLE".equals(status) && "DEPARTED".equals(reason)) { return status; }
        var facts = check.path("facts");
        if (!facts.isArray() || facts.size() != expected.size()) { throw invalid(); }
        for (int i = 0; i < expected.size(); i++) {
            Binding binding = expected.get(i);
            var fact = facts.get(i);
            if (!binding.matches(fact)) { return "SCHEDULE_CHANGED"; }
            if (!fact.path("unitPriceCents").isIntegralNumber() || fact.path("unitPriceCents").longValue() <= 0
                    || !fact.path("remaining").isInt() || fact.path("remaining").intValue() < 0) { throw invalid(); }
            if (binding.unitPriceCents != fact.path("unitPriceCents").longValue()) { return "PRICE_CHANGED"; }
            if ("FEASIBLE_AT_CHECK".equals(status) && binding.quantity > fact.path("remaining").intValue()) { throw invalid(); }
        }
        return status;
    }

    private String json(Object value) {
        try { return mapper.writeValueAsString(value); }
        catch (IOException failure) { throw invalid(); }
    }

    private <T> T parse(String value, Class<T> type) {
        try { return mapper.readValue(value, type); }
        catch (IOException failure) { throw new ToolFailure("INVALID_REFERENCE"); }
    }
    private static ToolFailure invalid() { return new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
}
