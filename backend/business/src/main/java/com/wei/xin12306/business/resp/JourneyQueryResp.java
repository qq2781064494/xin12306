package com.wei.xin12306.business.resp;

import com.wei.xin12306.business.service.journey.JourneyModel.Offer;

import java.math.BigDecimal;
import java.util.List;

/** 金额按单人展示；运行日和实际乘车日分别返回，防止跨天预订错车。 */
public record JourneyQueryResp(List<Journey> items, boolean hasMore, String searchEnd,
                               String inventoryUpdatedAt, double elapsedMillis) {
    public record Journey(String id, String departureDateTime, String arrivalDateTime,
                          long durationMinutes, int transferCount, BigDecimal price, List<Leg> legs) { }
    public record Leg(String ticketId, String runDate, String trainCode, String trainType,
                      String start, String end, int startIndex, int endIndex,
                      String departureDate, String arrivalDate, String startTime, String endTime,
                      long durationMinutes, long waitMinutes, String selectedSeatType,
                      List<Offer> offers) { }
}
