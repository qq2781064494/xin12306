package com.wei.xin12306.business.service.journey;

import java.math.BigDecimal;
import java.time.Instant;
import java.time.LocalDate;
import java.util.*;

/** 查询线程只读取不可变快照；运行实例始终以列车始发日区分，而不是旅客上车日。 */
public final class JourneyModel {
    private JourneyModel() { }

    public enum TrainCategory {
        ALL, HIGH_SPEED, CONVENTIONAL;

        public boolean accepts(String type) {
            boolean highSpeed = "G".equals(type) || "D".equals(type) || "C".equals(type);
            return this == ALL || (this == HIGH_SPEED ? highSpeed : !highSpeed);
        }
    }

    public enum SeatPolicy { SEATED_ONLY, ALLOW_STANDING, STANDING_ONLY }

    public record Offer(String code, String name, int remaining, BigDecimal price) { }

    public record Ticket(long id, String runId, LocalDate runDate, String trainCode, String trainType,
                         String start, String end, int from, int to, long departure, long arrival,
                         List<Offer> offers) {
        public Ticket { offers = List.copyOf(offers); }

        public List<Offer> available(SeatPolicy policy, int passengers) {
            return offers.stream().filter(o -> o.remaining >= passengers && o.price != null)
                    .filter(o -> switch (policy) {
                        case SEATED_ONLY -> !"WZ".equals(o.code);
                        case STANDING_ONLY -> "WZ".equals(o.code);
                        case ALLOW_STANDING -> true;
                    }).toList();
        }

        public Offer bestOffer(SeatPolicy policy, int passengers) {
            // 允许无座时优先保证有席，再在可用席别中取最低价。
            Offer best = null;
            for (var offer : offers) {
                boolean standing = "WZ".equals(offer.code);
                if (offer.remaining < passengers || offer.price == null
                        || (policy == SeatPolicy.SEATED_ONLY && standing)
                        || (policy == SeatPolicy.STANDING_ONLY && !standing)) { continue; }
                // 此方法在扫描热循环中调用，直接比较避免为每个连接创建 Stream/Comparator。
                if (best == null || ("WZ".equals(best.code) && !standing)
                        || (standing == "WZ".equals(best.code) && offer.price.compareTo(best.price) < 0)) {
                    best = offer;
                }
            }
            return best;
        }
    }

    public record Connection(int run, int fromStation, int toStation, Ticket ticket) { }

    public static final class Run {
        public final String id;
        private final Map<Long, Ticket> tickets;

        public Run(String id, Map<Long, Ticket> tickets) {
            this.id = id;
            this.tickets = Map.copyOf(tickets);
        }

        public Ticket interval(int from, int to) { return tickets.get(intervalKey(from, to)); }
    }

    public static long intervalKey(int from, int to) { return ((long) from << 32) | (to & 0xffffffffL); }

    public static final class Snapshot {
        public final long version;
        public final Instant updatedAt;
        public final Map<String, Integer> stations;
        public final Run[] runs;
        public final Map<Long, Ticket> tickets;
        public final Map<TrainCategory, Connection[]> connections;

        public Snapshot(long version, Instant updatedAt, Collection<Ticket> tickets) {
            this.version = version;
            this.updatedAt = updatedAt;
            var stationIds = new LinkedHashMap<String, Integer>();
            var grouped = new LinkedHashMap<String, Map<Long, Ticket>>();
            var byId = new HashMap<Long, Ticket>();
            for (var ticket : tickets) {
                stationIds.computeIfAbsent(ticket.start, key -> stationIds.size());
                stationIds.computeIfAbsent(ticket.end, key -> stationIds.size());
                grouped.computeIfAbsent(ticket.runId, key -> new HashMap<>())
                        .put(intervalKey(ticket.from, ticket.to), ticket);
                byId.put(ticket.id, ticket);
            }
            this.stations = Map.copyOf(stationIds);
            this.tickets = Map.copyOf(byId);
            this.runs = grouped.entrySet().stream().map(e -> new Run(e.getKey(), e.getValue())).toArray(Run[]::new);
            var runIds = new HashMap<String, Integer>();
            for (int i = 0; i < runs.length; i++) { runIds.put(runs[i].id, i); }
            // CSA 仅扫描相邻停靠站；完整区间余票另存于 Run，不能把相邻有座误认为全程同座。
            var adjacent = tickets.stream().filter(t -> t.to == t.from + 1 && t.arrival >= t.departure)
                    .map(t -> new Connection(runIds.get(t.runId), stationIds.get(t.start), stationIds.get(t.end), t))
                    .sorted(Comparator.comparingLong((Connection c) -> c.ticket.departure)
                            .thenComparingInt(Connection::run).thenComparingInt(c -> c.ticket.from)).toList();
            var partitioned = new EnumMap<TrainCategory, Connection[]>(TrainCategory.class);
            for (var category : TrainCategory.values()) {
                partitioned.put(category, adjacent.stream().filter(c -> category.accepts(c.ticket.trainType))
                        .toArray(Connection[]::new));
            }
            this.connections = Collections.unmodifiableMap(partitioned);
        }
    }

    public record Query(String start, String end, long earliestDeparture, long lastDeparture, long searchEnd,
                        TrainCategory category, SeatPolicy policy, int passengers) { }

    /** 持久化链表共享后续行程，扫描时不反复复制整条路线。 */
    public record Path(Ticket leg, Offer selected, Path next, long arrival, int legCount, BigDecimal price) {
        public static Path prepend(Ticket leg, Offer offer, Path suffix) {
            return new Path(leg, offer, suffix, suffix == null ? leg.arrival : suffix.arrival,
                    suffix == null ? 1 : suffix.legCount + 1,
                    offer.price.add(suffix == null ? BigDecimal.ZERO : suffix.price));
        }
        public long duration() { return arrival - leg.departure; }
        public String key() { return leg.id + (next == null ? "" : ":" + next.key()); }
    }
}
