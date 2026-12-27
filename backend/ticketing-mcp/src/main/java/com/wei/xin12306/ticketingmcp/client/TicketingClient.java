package com.wei.xin12306.ticketingmcp.client;

import com.fasterxml.jackson.databind.JsonNode;
import com.wei.xin12306.ticketingmcp.security.Delegation;
import java.util.Map;

/** 显式接口白名单，调用方不能传入 URL、HTTP 方法或后台管理路径。 */
public interface TicketingClient {
    enum Operation {
        STATIONS(false, "/station/query-all"), TRAINS(false, "/train/query-all"),
        STOPS(false, "/daily-train-station/query-by-train-code"), DIRECT(false, "/daily-train-ticket/query-list"),
        JOURNEYS(false, "/journey/query"), PASSENGERS(true, "/passenger/query-list"),
        TICKETS(true, "/ticket/query-list"), QUEUE(false, "/confirm-order/query-line-count/"),
        ADMISSION(false, "/confirm-order/requests/"), WINDOW(false, "/rail-availability/window"),
        SEAT_OPTIONS(false, "/rail-availability/seat-options"), MY_ORDERS(false, "/confirm-order/my-orders");
        final boolean member;
        final String path;
        Operation(boolean member, String path) { this.member = member; this.path = path; }
    }
    JsonNode get(Operation operation, Map<String, Object> query, String resourceId, Delegation grant);
    /** POST 只用于批量读取可用性，不允许调用方指定路径或携带个人报价引用。 */
    JsonNode availability(Map<String, Object> request, Delegation grant);
    enum Booking { PREPARE, SUBMIT, STATUS, PREPARE_CANCEL, CANCEL }
    JsonNode booking(Booking action, String resource, Map<String, Object> body, Delegation grant);
}
