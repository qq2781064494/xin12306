package com.wei.xin12306.ticketingmcp.tool;

import com.fasterxml.jackson.databind.JsonNode;
import com.wei.xin12306.ticketingmcp.ToolFailure;
import com.wei.xin12306.ticketingmcp.client.TicketingClient;
import com.wei.xin12306.ticketingmcp.security.Delegation;
import com.wei.xin12306.ticketingmcp.security.ReferenceCodec;

import java.time.Instant;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.util.*;

import static com.wei.xin12306.ticketingmcp.client.TicketingClient.Booking.*;

/** 仅接受精确委托的操作号。验证码核验、幂等受理、持久核单均由 Business 执行。 */
final class BookingTools {
    static final Set<String> NAMES = Set.of("prepare_booking", "submit_booking", "get_booking_status",
            "prepare_queue_cancel", "cancel_queue");
    private static final Set<String> STATES = Set.of("AWAITING_CONFIRMATION", "CONFIRMED", "RECONCILING",
            "QUEUED", "ACCEPTED", "WAITING", "PROCESSING", "ISSUING", "ISSUED", "FAILED", "NO_STOCK",
            "CANCELED", "REJECTED", "EXPIRED", "CANCEL_DENIED", "ADMISSION_BUSY", "NEEDS_REVIEW");
    private static final String IDENTIFIER = "[a-f0-9]{32}";
    private final TicketingClient client;
    private final ReferenceCodec refs;
    private final AvailabilityTools availability;

    BookingTools(TicketingClient client, ReferenceCodec refs, AvailabilityTools availability) {
        this.client = client;
        this.refs = refs;
        this.availability = availability;
    }

    Map<String, Object> call(String name, Map<String, Object> args, Delegation grant) {
        String operation = (String) args.get("operationId");
        if (!grant.operationIds().contains(operation)) { throw new ToolFailure("RESOURCE_NOT_ALLOWED"); }
        JsonNode result;
        switch (name) {
            case "prepare_booking" -> {
                var quote = availability.confirmedQuote((String) args.get("quoteRef"), grant);
                String passenger = refs.decode(grant, "passenger", (String) args.get("passengerRef"));
                if (!passenger.matches("[1-9][0-9]{0,18}")) { throw new ToolFailure("INVALID_REFERENCE"); }
                result = client.booking(PREPARE, null, Map.of("operationId", operation, "slotId", args.get("slotId"),
                        "ticketId", quote.ticketId(), "runDate", quote.runDate(), "trainCode", quote.trainCode(),
                        "start", quote.start(), "end", quote.end(), "seatType", quote.seatType(),
                        "unitPriceCents", quote.unitPriceCents(), "passengerIds", List.of(passenger)), grant);
                if (!args.get("slotId").equals(result.path("slotId").asText())
                        || !quote.ticketId().equals(result.path("ticketId").asText())
                        || !quote.runDate().equals(result.path("runDate").asText())
                        || !quote.trainCode().equals(result.path("trainCode").asText())
                        || !quote.start().equals(result.path("start").asText()) || !quote.end().equals(result.path("end").asText())
                        || !quote.seatType().equals(result.path("seatType").asText())
                        || quote.unitPriceCents() != result.path("unitPriceCents").asLong()
                        || !quote.departureDateTime().equals(result.path("departureDateTime").asText())
                        || !quote.arrivalDateTime().equals(result.path("arrivalDateTime").asText())) { throw invalid(); }
            }
            case "get_booking_status" -> result = client.booking(STATUS, operation, Map.of(), grant);
            case "prepare_queue_cancel" -> {
                String origin = refs.decode(grant, "booking-order", (String) args.get("orderRef"));
                if (!grant.operationIds().contains(origin) || origin.equals(operation)) {
                    throw new ToolFailure("RESOURCE_NOT_ALLOWED");
                }
                // 引用不携带原始订单号，只能按同一委托的原购买操作回查其本人订单。
                var status = client.booking(STATUS, origin, Map.of(), grant);
                String order = status.path("orderId").asText("");
                if (!origin.equals(status.path("operationId").asText()) || !"PURCHASE".equals(status.path("operationType").asText())
                        || !order.matches("[1-9][0-9]{0,18}")) { throw invalid(); }
                result = client.booking(PREPARE_CANCEL, null, Map.of("operationId", operation, "orderId", order), grant);
                if (!order.equals(result.path("orderId").asText())) { throw invalid(); }
            }
            case "submit_booking", "cancel_queue" -> {
                boolean cancel = name.equals("cancel_queue");
                String reference = refs.decode(grant, cancel ? "booking-cancel" : "booking-purchase",
                        (String) args.get("intentRef"));
                if (!reference.startsWith(operation + "/") || !reference.substring(33).matches(IDENTIFIER)) {
                    throw new ToolFailure("INVALID_REFERENCE");
                }
                String intent = reference.substring(33);
                // 本人挑战会递增意图版本。传递本人确认返回的版本和一次性引用，不接收原图形码。
                result = client.booking(cancel ? CANCEL : SUBMIT, intent, Map.of("operationId", operation,
                        "version", args.get("version"), "confirmationRef", args.get("confirmationRef")), grant);
                if (!intent.equals(result.path("intentId").asText())) { throw invalid(); }
            }
            default -> throw new ToolFailure("TOOL_NOT_ALLOWED");
        }
        String type = result.path("operationType").asText();
        if (!name.equals("get_booking_status") &&
                !(name.contains("cancel") ? "CANCEL" : "PURCHASE").equals(type)) { throw invalid(); }
        return project(result, grant, operation);
    }

    private Map<String, Object> project(JsonNode row, Delegation grant, String op) {
        String type = row.path("operationType").asText();
        String intent = row.path("intentId").asText();
        String state = row.path("businessState").asText();
        String order = row.path("orderState").asText(null);
        if (!op.equals(row.path("operationId").asText()) || !Set.of("PURCHASE", "CANCEL").contains(type)
                || !intent.matches(IDENTIFIER) || !row.path("slotId").asText().matches(IDENTIFIER)
                || !STATES.contains(state) || (order != null && !STATES.contains(order))
                || !row.path("trainCode").asText().matches("[A-Z]?[0-9]{1,5}") || !row.path("seatType").asText().matches("[1-5]")
                || !row.path("start").isTextual() || !row.path("end").isTextual()
                || !row.path("version").isIntegralNumber() || row.path("version").asLong() < 1
                || !row.path("quantity").isInt() || row.path("quantity").asInt() != 1
                || !row.path("unitPriceCents").isIntegralNumber() || row.path("unitPriceCents").asLong() < 1
                || !row.path("totalCents").isIntegralNumber() || row.path("totalCents").asLong() != row.path("unitPriceCents").asLong()) {
            throw invalid();
        }
        boolean cancel = type.equals("CANCEL");
        var data = new LinkedHashMap<String, Object>();
        for (String field : List.of("operationId", "operationType", "slotId", "intentId", "businessState",
                "trainCode", "start", "end", "seatType")) {
            data.put(field, row.get(field).asText());
        }
        for (String field : List.of("operationTerminal", "orderTerminal", "safeToRebook", "cancelEligible")) {
            if (!row.path(field).isBoolean()) { throw invalid(); }
            data.put(field, row.get(field).booleanValue());
        }
        if (row.path("safeToRebook").asBoolean() && (cancel || !row.path("operationTerminal").asBoolean()
                || !Set.of("REJECTED", "EXPIRED", "NO_STOCK", "CANCELED", "FAILED", "ADMISSION_BUSY").contains(state))) {
            throw invalid();
        }
        data.put("quantity", 1);
        data.put("orderState", order);
        data.put("version", row.get("version").longValue());
        data.put("unitPriceCents", row.get("unitPriceCents").longValue());
        data.put("totalCents", row.get("totalCents").longValue());
        data.put("runDate", LocalDate.parse(row.path("runDate").asText()).toString());
        data.put("expiresAt", Instant.parse(row.path("expiresAt").asText()).toString());
        for (String field : List.of("departureDateTime", "arrivalDateTime")) {
            data.put(field, OffsetDateTime.parse(row.path(field).asText()).toString());
        }
        data.put("intentRef", refs.encode(grant, cancel ? "booking-cancel" : "booking-purchase", op + "/" + intent));
        data.put("orderRef", row.hasNonNull("orderId") ? refs.encode(grant, cancel ? "booking-cancel-order" : "booking-order", op) : null);
        data.put("requestRef", row.hasNonNull("requestId") ? refs.encode(grant, "booking-request", op) : null);
        data.put("nextAction", switch (state) {
            case "AWAITING_CONFIRMATION" -> "CONFIRM_ON_TICKETING_PAGE";
            case "CONFIRMED" -> "CHECK_EXECUTION_PERMISSION";
            default -> row.path("operationTerminal").asBoolean() ? "REVIEW_RESULT" : "RECONCILE_ORIGINAL_OPERATION";
        });
        return data;
    }

    private static ToolFailure invalid() { return new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
}
