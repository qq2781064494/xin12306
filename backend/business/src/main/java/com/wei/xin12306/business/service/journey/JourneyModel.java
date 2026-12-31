package com.wei.xin12306.business.service.journey;

import java.math.BigDecimal;
import java.time.Instant;
import java.time.LocalDate;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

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
        // 将两站分别索引。原来打包的 long 在哈希时会把起止站序异或，长线路大量碰撞。
        private final Map<Integer, Map<Integer, Ticket>> intervals = new HashMap<>();

        private Run(String id) { this.id = id; }

        public Run(String id, Map<Long, Ticket> tickets) {
            this(id);
            tickets.forEach((key, ticket) -> add((int) (key >>> 32), key.intValue(), ticket));
        }

        private void add(int from, int to, Ticket ticket) {
            intervals.computeIfAbsent(from, ignored -> new HashMap<>()).put(to, Objects.requireNonNull(ticket));
        }

        public Ticket interval(int from, int to) {
            var row = intervals.get(from);
            return row == null ? null : row.get(to);
        }
    }

    public static long intervalKey(int from, int to) { return ((long) from << 32) | (to & 0xffffffffL); }

    public static final class Snapshot {
        public final long version;
        public final Instant updatedAt;
        public final Map<String, Integer> stations;
        public final Run[] runs;
        public final Map<Long, Ticket> tickets;
        public final Map<TrainCategory, Connection[]> connections;

        // 每次发布自然换代；只共用不可变的 CSA 候选，不保留请求、用户或复核后的报价。
        private record Search(CsaJourneyPlanner planner, Query query) { }
        private record Plan(List<Path> paths, boolean retained) { }
        private final Map<Search, Plan> plans = new ConcurrentHashMap<>();
        private final AtomicLong budget = new AtomicLong(32_768);

        List<Path> candidates(CsaJourneyPlanner planner, Query query) {
            var key = new Search(planner, query);
            // 同一条件并发只扫一次；异常不入表，后续请求仍可重试。
            var plan = plans.computeIfAbsent(key, search -> {
                var paths = List.copyOf(planner.search(this, query));
                // 每项收取 512 个基础单位，另按全部路段计费；空结果也受 64 项上限约束。
                long cost = 512L + paths.stream().mapToLong(Path::legCount).sum();
                long before = budget.getAndUpdate(left -> left >= cost ? left - cost : left);
                return new Plan(paths, before >= cost);
            });
            // 超预算仍返回完整结果；并发读者只清理这一实例，不能误删内容相等的新计算。
            if (!plan.retained) {
                plans.computeIfPresent(key, (k, current) -> current == plan ? null : current);
            }
            return plan.paths;
        }

        public Snapshot(long version, Instant updatedAt, Collection<Ticket> tickets) {
            this.version = version;
            this.updatedAt = updatedAt;
            var stationIds = new LinkedHashMap<String, Integer>();
            var grouped = new LinkedHashMap<String, Run>();
            var byId = new HashMap<Long, Ticket>(tickets.size() * 4 / 3 + 1);
            for (var ticket : tickets) {
                stationIds.computeIfAbsent(ticket.start, key -> stationIds.size());
                stationIds.computeIfAbsent(ticket.end, key -> stationIds.size());
                grouped.computeIfAbsent(ticket.runId, Run::new).add(ticket.from, ticket.to, ticket);
                byId.put(ticket.id, ticket);
            }
            this.stations = Map.copyOf(stationIds);
            // byId 为本次构造私有，发布后不再写入。保留车次首次出现顺序作为平分依据。
            this.tickets = Collections.unmodifiableMap(byId);
            this.runs = grouped.values().toArray(Run[]::new);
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
