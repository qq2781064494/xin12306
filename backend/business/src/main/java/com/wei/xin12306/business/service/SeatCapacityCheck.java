package com.wei.xin12306.business.service;

import java.util.*;

/** 同一运行实例、同一席别的内存试配。不修改库存，也不向外暴露座位或占用位图。 */
final class SeatCapacityCheck {
    static final int MAX_SEATS = 4096;
    private static final int MAX_ATTEMPTS = 100_000;

    record Need(int from, int to, int quantity, int remaining) { }
    record Verdict(String status, String reason, Integer conflictFrom, Integer conflictTo) {
        static Verdict unknown(String reason) { return new Verdict("UNVERIFIED", reason, null, null); }
        static Verdict no(String reason, int from, int to) { return new Verdict("INFEASIBLE", reason, from, to); }
        static Verdict yes() { return new Verdict("FEASIBLE_AT_CHECK", "SNAPSHOT_ONLY", null, null); }
    }
    private record Choice(Need need, List<Integer> seats) { }

    private SeatCapacityCheck() { }

    static Verdict verify(List<Need> needs, Map<Integer, Integer> adjacent, List<String> seats) {
        if (needs.isEmpty() || seats.size() > MAX_SEATS) { return Verdict.unknown("SIZE_BUDGET"); }
        int width = seats.isEmpty() ? 0 : seats.get(0).length();
        if (width > 512 || seats.stream().anyMatch(bits -> bits.length() != width
                || !bits.chars().allMatch(bit -> bit == '0' || bit == '1'))) {
            return Verdict.unknown("INVALID_BITMAP");
        }
        // 和正式扣座路径相同，sell 的 0 位保留，站序从 1 开始，终到站不占用下一段。
        int[] demand = new int[512];
        int people = 0;
        for (Need n : needs) {
            if (n.from < 1 || n.from >= n.to || n.to > 512 || n.quantity < 1 || n.remaining < 0) {
                return Verdict.unknown("INVALID_INTERVAL");
            }
            if ((people += n.quantity) > 10) { return Verdict.unknown("SIZE_BUDGET"); }
            for (int i = n.from; i < n.to; i++) { demand[i] += n.quantity; }
        }
        for (int i = 1; i < demand.length; i++) {
            if (demand[i] == 0) { continue; }
            Integer reported = adjacent.get(i);
            if (reported == null || reported < 0) { return Verdict.unknown("MISSING_ADJACENT_STOCK"); }
            if (reported < demand[i]) { return Verdict.no("ADJACENT_STOCK", i, i + 1); }
            if (i >= width) { return Verdict.unknown("MISSING_SEATS"); }
            int free = 0;
            for (String bits : seats) { if (bits.charAt(i) == '0') { free++; } }
            if (free != reported) { return Verdict.unknown("INCONSISTENT_STOCK"); }
        }

        var choices = new ArrayList<Choice>();
        for (Need n : needs) {
            if (n.remaining < n.quantity) { return Verdict.no("INTERVAL_STOCK", n.from, n.to); }
            var eligible = new ArrayList<Integer>();
            for (int id = 0; id < seats.size(); id++) {
                String bits = seats.get(id);
                if (bits.length() < n.to) { return Verdict.unknown("INVALID_BITMAP"); }
                int occupied = bits.indexOf('1', n.from);
                if (occupied < 0 || occupied >= n.to) { eligible.add(id); }
            }
            if (eligible.size() < n.quantity) { return Verdict.no("NO_CONTINUOUS_SEAT", n.from, n.to); }
            if (eligible.size() != n.remaining) { return Verdict.unknown("INCONSISTENT_STOCK"); }
            for (int i = 0; i < n.quantity; i++) { choices.add(new Choice(n, eligible)); }
        }
        // 先处理候选最少者。不能把一次贪心碰撞或达到搜索预算当作已证明无解。
        choices.sort(Comparator.comparingInt(c -> c.seats.size()));
        return allocate(choices, new int[choices.size()], 0, new int[]{MAX_ATTEMPTS});
    }

    private static Verdict allocate(List<Choice> choices, int[] assigned, int at, int[] budget) {
        if (at == assigned.length) { return Verdict.yes(); }
        var current = choices.get(at);
        for (int seat : current.seats) {
            if (--budget[0] < 0) { return Verdict.unknown("SEARCH_BUDGET"); }
            boolean collision = false;
            for (int prev = 0; prev < at; prev++) {
                var earlier = choices.get(prev).need;
                if (assigned[prev] == seat && current.need.from < earlier.to && earlier.from < current.need.to) {
                    collision = true;
                    break;
                }
            }
            if (collision) { continue; }
            assigned[at] = seat;
            var result = allocate(choices, assigned, at + 1, budget);
            if (!"INFEASIBLE".equals(result.status)) { return result; }
        }
        return new Verdict("INFEASIBLE", "SHARED_SEAT_CONFLICT", null, null);
    }
}
