package com.wei.xin12306.business.service.journey;

import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalTime;
import java.util.*;

import static com.wei.xin12306.business.service.journey.JourneyModel.*;
import static org.junit.jupiter.api.Assertions.*;

/** 用完整区间图的穷举结果校验 CSA，而非再次实现相同的扫描过程。 */
class CsaJourneyPlannerTest {
    private static final LocalDate DAY = LocalDate.of(2027, 1, 1);
    private static final long BASE = JourneyRepository.minute(DAY, LocalTime.MIN);
    private final CsaJourneyPlanner planner = new CsaJourneyPlanner(20);
    private long id;

    private Ticket ticket(String run, String type, String fromName, String toName,
                          int from, int to, int departure, int arrival, int seated, int standing) {
        return new Ticket(++id, DAY + "/" + run, DAY, run, type, fromName, toName, from, to,
                BASE + departure, BASE + arrival,
                List.of(new Offer("2", "Seat", seated, BigDecimal.TEN),
                        new Offer("WZ", "Standing", standing, BigDecimal.ONE)));
    }

    private Snapshot snapshot(Ticket... tickets) { return new Snapshot(1, Instant.now(), List.of(tickets)); }
    private Query query(TrainCategory category, SeatPolicy policy) {
        return new Query("A", "B", BASE, BASE + 1439, BASE + 4320, category, policy, 1);
    }

    @Test
    void findsTransferAndDirectDeparturesAndOrdersByElapsedDuration() {
        var first = ticket("G1", "G", "A", "C", 1, 2, 490, 540, 3, 2);
        var second = ticket("G2", "G", "C", "B", 1, 2, 560, 610, 3, 2);
        var direct = ticket("G3", "G", "A", "B", 1, 2, 510, 660, 3, 2);
        var result = planner.search(snapshot(first, second, direct), query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY));
        assertEquals(2, result.size());
        assertEquals(120, result.get(0).duration());
        assertEquals(2, result.get(0).legCount());
        assertEquals(1, result.get(1).legCount());
    }

    @Test
    void allLegsMustMatchTrainCategoryAndSeatPolicy() {
        var high = ticket("G1", "G", "A", "C", 1, 2, 480, 540, 2, 2);
        var conventional = ticket("K1", "K", "C", "B", 1, 2, 560, 650, 0, 2);
        var snapshot = snapshot(high, conventional);
        assertTrue(planner.search(snapshot, query(TrainCategory.HIGH_SPEED, SeatPolicy.ALLOW_STANDING)).isEmpty());
        assertTrue(planner.search(snapshot, query(TrainCategory.CONVENTIONAL, SeatPolicy.ALLOW_STANDING)).isEmpty());
        assertTrue(planner.search(snapshot, query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY)).isEmpty());
        var mixed = planner.search(snapshot, query(TrainCategory.ALL, SeatPolicy.ALLOW_STANDING)).get(0);
        assertEquals("2", mixed.selected().code());
        assertEquals("WZ", mixed.next().selected().code());
        var standing = planner.search(snapshot, query(TrainCategory.ALL, SeatPolicy.STANDING_ONLY)).get(0);
        assertEquals("WZ", standing.selected().code());
        assertEquals("WZ", standing.next().selected().code());
    }

    @Test
    void minimumTransferIsInclusiveAndThroughTrainDoesNotRequireTransferBuffer() {
        var first = ticket("D1", "D", "A", "C", 1, 2, 480, 540, 2, 0);
        var tooEarly = ticket("D2", "D", "C", "B", 1, 2, 559, 600, 2, 0);
        assertTrue(planner.search(snapshot(first, tooEarly), query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY)).isEmpty());
        var onward = ticket("D1", "D", "C", "B", 2, 3, 542, 600, 2, 0);
        var full = ticket("D1", "D", "A", "B", 1, 3, 480, 600, 2, 0);
        var result = planner.search(snapshot(first, onward, full), query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY));
        assertEquals(1, result.size());
        assertEquals(full.id(), result.get(0).leg().id());
        assertEquals(1, result.get(0).legCount());
    }

    @Test
    void adjacentSeatsCannotBeCombinedWhenTheFullIntervalHasNoSeat() {
        var first = ticket("G1", "G", "A", "C", 1, 2, 480, 540, 2, 1);
        var onward = ticket("G1", "G", "C", "B", 2, 3, 570, 620, 2, 1);
        var full = ticket("G1", "G", "A", "B", 1, 3, 480, 620, 0, 1);
        assertTrue(planner.search(snapshot(first, onward, full), query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY)).isEmpty());
        assertEquals(1, planner.search(snapshot(first, onward, full), query(TrainCategory.ALL, SeatPolicy.STANDING_ONLY)).size());
    }

    @Test
    void retainsEarlierAlightingWhenLongerThroughIntervalIsSoldOut() {
        var a = ticket("G1", "G", "A", "C", 1, 2, 480, 500, 1, 0);
        var b = ticket("G1", "G", "C", "D", 2, 3, 505, 530, 1, 0);
        var c = ticket("G1", "G", "D", "B", 3, 4, 535, 560, 1, 0);
        var ac = ticket("G1", "G", "A", "D", 1, 3, 480, 530, 0, 0);
        var ab = ticket("G1", "G", "A", "B", 1, 4, 480, 560, 0, 0);
        var cb = ticket("G1", "G", "C", "B", 2, 4, 505, 560, 1, 0);
        var alternative = ticket("G2", "G", "C", "B", 1, 2, 525, 620, 1, 0);
        var result = planner.search(snapshot(a, b, c, ac, ab, cb, alternative), query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY));
        assertEquals(1, result.size());
        assertEquals(BASE + 620, result.get(0).arrival());
        assertEquals("G2", result.get(0).next().leg().trainCode());
    }

    @Test
    void preservesRunIdentityAcrossMidnightAndDoesNotCapTransfersAtTwo() {
        var a = ticket("D1", "D", "A", "C", 1, 2, 1380, 1470, 2, 0);
        var b = ticket("D2", "D", "C", "D", 1, 2, 1490, 1520, 2, 0);
        var c = ticket("D3", "D", "D", "E", 1, 2, 1540, 1570, 2, 0);
        var d = ticket("D4", "D", "E", "B", 1, 2, 1590, 1620, 2, 0);
        var result = planner.search(snapshot(a, b, c, d), query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY));
        assertEquals(4, result.get(0).legCount());
        assertEquals(DAY, result.get(0).leg().runDate());
        assertEquals(240, result.get(0).duration());
    }

    @Test
    void rejectsInsufficientGroupStockAndDoesNotInventStationTransfers() {
        var ticket = ticket("K1", "K", "A", "B", 1, 2, 480, 600, 1, 1);
        var base = query(TrainCategory.ALL, SeatPolicy.ALLOW_STANDING);
        assertTrue(planner.search(snapshot(ticket), new Query("A", "B", base.earliestDeparture(), base.lastDeparture(),
                base.searchEnd(), base.category(), base.policy(), 2)).isEmpty());
        assertTrue(planner.search(snapshot(ticket), new Query("Unknown", "B", BASE, BASE + 1439,
                BASE + 4320, TrainCategory.ALL, SeatPolicy.SEATED_ONLY, 1)).isEmpty());
    }

    @Test
    void matchesIndependentExhaustiveSearchOnRandomSmallTimetables() {
        for (int seed = 0; seed < 120; seed++) {
            var random = new Random(seed);
            var tickets = new ArrayList<Ticket>();
            for (int run = 0; run < 14; run++) {
                int first = random.nextInt(3), last = first + 1 + random.nextInt(4 - first);
                int departure = 420 + random.nextInt(240);
                int legMinutes = 15 + random.nextInt(35);
                boolean[][] freeSeats = new boolean[2][last - first];
                int[] standingSegments = new int[last - first];
                for (int segment = 0; segment < last - first; segment++) {
                    for (var seat : freeSeats) { seat[segment] = random.nextBoolean(); }
                    standingSegments[segment] = random.nextInt(2);
                }
                for (int from = first; from < last; from++) {
                    for (int to = from + 1; to <= last; to++) {
                        String a = from == 0 ? "A" : "S" + from;
                        String b = to == 4 ? "B" : "S" + to;
                        int seated = 0, standing = Integer.MAX_VALUE;
                        // 从真实座位区间位图导出库存，保证完整区间与相邻区间的物理一致性。
                        for (var seat : freeSeats) {
                            boolean available = true;
                            for (int segment = from; segment < to; segment++) { available &= seat[segment - first]; }
                            if (available) { seated++; }
                        }
                        for (int segment = from; segment < to; segment++) {
                            standing = Math.min(standing, standingSegments[segment - first]);
                        }
                        tickets.add(ticket("G" + run, "G", a, b, from + 1, to + 1,
                                departure + (from - first) * (legMinutes + 5),
                                departure + (to - first) * (legMinutes + 5) - 5,
                                seated, standing));
                    }
                }
            }
            var snapshot = new Snapshot(1, Instant.now(), tickets);
            for (var policy : SeatPolicy.values()) {
                var q = query(TrainCategory.ALL, policy);
                var actual = new HashMap<String, Long>();
                for (var path : planner.search(snapshot, q)) { actual.put(path.leg().runId(), path.arrival()); }
                var expected = new HashMap<String, Long>();
                for (var ticket : tickets) {
                    if (!ticket.start().equals("A") || ticket.bestOffer(policy, 1) == null) { continue; }
                    long arrival = exhaustive(tickets, ticket.end(), ticket.arrival(), ticket.runId(), policy);
                    if (arrival != Long.MAX_VALUE) { expected.merge(ticket.runId(), arrival, Math::min); }
                }
                assertEquals(expected, actual, "seed=" + seed + " policy=" + policy);
            }
        }
    }

    private long exhaustive(List<Ticket> tickets, String station, long arrival, String incoming, SeatPolicy policy) {
        if (station.equals("B")) { return arrival; }
        long best = Long.MAX_VALUE;
        for (var ticket : tickets) {
            if (!ticket.start().equals(station) || ticket.runId().equals(incoming)
                    || ticket.departure() < arrival + 20 || ticket.bestOffer(policy, 1) == null) { continue; }
            best = Math.min(best, exhaustive(tickets, ticket.end(), ticket.arrival(), ticket.runId(), policy));
        }
        return best;
    }

    @Test
    void doesNotRecommendLeavingAndReturningToTheOriginToWaitForATrain() {
        var out = ticket("D1", "D", "A", "C", 1, 2, 480, 540, 2, 0);
        var back = ticket("D2", "D", "C", "A", 1, 2, 600, 660, 2, 0);
        var direct = ticket("D3", "D", "A", "B", 1, 2, 720, 780, 2, 0);
        var result = planner.search(snapshot(out, back, direct), query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY));
        assertEquals(1, result.size());
        assertEquals("D3", result.get(0).leg().trainCode());
    }

    @Test
    void warmScanBenchmarkUsesFiftyThousandConnectionsWithoutAnyDatabase() {
        var tickets = new ArrayList<Ticket>();
        for (int run = 0; run < 25000; run++) {
            int departure = 300 + run % 1000;
            String hub = "Hub" + run % 300;
            tickets.add(ticket("G" + run, "G", "A", hub, 1, 2, departure, departure + 40, 3, 2));
            tickets.add(ticket("G" + run, "G", hub, "B", 2, 3, departure + 45, departure + 85, 3, 2));
            tickets.add(ticket("G" + run, "G", "A", "B", 1, 3, departure, departure + 85, 3, 2));
        }
        var snapshot = new Snapshot(1, Instant.now(), tickets);
        var query = query(TrainCategory.ALL, SeatPolicy.SEATED_ONLY);
        for (int i = 0; i < 3; i++) { assertFalse(planner.search(snapshot, query).isEmpty()); }
        long[] nanos = new long[12];
        for (int i = 0; i < nanos.length; i++) {
            long start = System.nanoTime();
            assertFalse(planner.search(snapshot, query).isEmpty());
            nanos[i] = System.nanoTime() - start;
        }
        Arrays.sort(nanos);
        System.out.printf(Locale.ROOT, "CSA benchmark: connections=50000 p50=%.3fms p95=%.3fms%n",
                nanos[6] / 1_000_000.0, nanos[11] / 1_000_000.0);
    }
}
