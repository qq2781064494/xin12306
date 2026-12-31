package com.wei.xin12306.business.service.journey;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.util.*;

import static com.wei.xin12306.business.service.journey.JourneyModel.*;

/** 容量约束的 profile CSA：反向扫描时刻表，查询热循环不访问数据库或 Redis。 */
@Component
public class CsaJourneyPlanner {
    private final int transferMinutes;

    public CsaJourneyPlanner(@Value("${railway.journey.transfer-minutes:20}") int transferMinutes) {
        if (transferMinutes < 1 || transferMinutes > 240) {
            throw new IllegalArgumentException("同站最短换乘时间必须在1至240分钟之间");
        }
        this.transferMinutes = transferMinutes;
    }

    private static final Comparator<Path> EARLIEST = Comparator.comparingLong(Path::arrival)
            .thenComparingInt(Path::legCount).thenComparing(Path::price);
    public static final Comparator<Path> RECOMMENDATION = Comparator.comparingLong(Path::duration)
            .thenComparingLong(Path::arrival).thenComparingInt(Path::legCount).thenComparing(Path::key);

    public List<Path> search(Snapshot snapshot, Query query) {
        Integer source = snapshot.stations.get(query.start());
        Integer destination = snapshot.stations.get(query.end());
        if (source == null || destination == null || source.equals(destination)) { return List.of(); }
        var profiles = new Profile[snapshot.stations.size()];
        var continuations = new ArrayList<List<Path>>(Collections.nCopies(snapshot.runs.length, null));
        var results = new LinkedHashMap<String, Path>();
        var connections = snapshot.connections.get(query.category());
        int last = upperBound(connections, query.searchEnd());
        for (int i = last - 1; i >= 0; i--) {
            var connection = connections[i];
            var edge = connection.ticket();
            if (edge.departure() < query.earliestDeparture()) { break; }
            // 返回起点再出发等价于原地等待；不将这种跨天绕圈作为中转推荐。
            if (connection.toStation() == source) { continue; }
            if (edge.arrival() > query.searchEnd()) { continue; }
            var candidates = new ArrayList<Path>();
            var continuation = continuations.get(connection.run());
            if (continuation != null) {
                for (var tail : continuation) {
                    // 必须连续续乘同一运行实例，且上车至最终下车的整个区间都能购买同一席别。
                    if (tail.leg().from() != edge.to()) { continue; }
                    var fullLeg = snapshot.runs[connection.run()].interval(edge.from(), tail.leg().to());
                    if (fullLeg == null) { continue; }
                    var offer = fullLeg.bestOffer(query.policy(), query.passengers());
                    if (offer != null) { candidates.add(Path.prepend(fullLeg, offer, tail.next())); }
                }
            }
            Path suffix = null;
            boolean canAlight = connection.toStation() == destination;
            var profile = profiles[connection.toStation()];
            if (!canAlight && profile != null) {
                suffix = profile.after(edge.arrival() + transferMinutes, edge.runId());
                canAlight = suffix != null;
            }
            if (canAlight) {
                var offer = edge.bestOffer(query.policy(), query.passengers());
                if (offer != null) { candidates.add(Path.prepend(edge, offer, suffix)); }
            }
            // 不可只保留全局最快的车内状态：不同下车站的完整区间余票可售性不同。
            continuations.set(connection.run(), candidates);
            if (candidates.isEmpty()) { continue; }
            var best = Collections.min(candidates, EARLIEST);
            int from = connection.fromStation();
            // 上面已排除回到起点的边，起点只收集结果，不会被当作换乘站查询。
            if (from == source) {
                if (edge.departure() <= query.lastDeparture()) {
                    results.merge(best.key(), best, (a, b) -> EARLIEST.compare(a, b) <= 0 ? a : b);
                }
            } else {
                if (profiles[from] == null) { profiles[from] = new Profile(); }
                profiles[from].add(edge.departure(), best);
            }
        }
        return results.values().stream().sorted(RECOMMENDATION).toList();
    }

    private static int upperBound(Connection[] connections, long time) {
        int low = 0, high = connections.length;
        while (low < high) {
            int middle = (low + high) >>> 1;
            if (connections[middle].ticket().departure() <= time) { low = middle + 1; }
            else { high = middle; }
        }
        return low;
    }

    private record Entry(long departure, Path first, Path second) { }

    private static final class Profile {
        private final List<Entry> entries = new ArrayList<>();

        void add(long departure, Path candidate) {
            int last = entries.size() - 1;
            if (last < 0) {
                entries.add(new Entry(departure, candidate, null));
                return;
            }
            var previous = entries.get(last);
            boolean sameRun = candidate.leg().runId().equals(previous.first.leg().runId());
            // 只保留不同首程车次的前两名。平分时新候选优先，等价于原来的稳定排序。
            Entry next;
            if (EARLIEST.compare(candidate, previous.first) <= 0) {
                next = new Entry(departure, candidate, sameRun ? previous.second : previous.first);
            } else {
                // 两名都不变时，无需为更早的出发时间重复记录同一对路径。
                if (sameRun || previous.second != null && EARLIEST.compare(candidate, previous.second) > 0) { return; }
                next = new Entry(departure, previous.first, candidate);
            }
            if (previous.departure == departure) { entries.set(last, next); }
            else { entries.add(next); }
        }

        Path after(long time, String excludedRun) {
            int low = 0, high = entries.size();
            // entries 按出发时间递减，二分定位所有可赶上后续车次的累计最优状态。
            while (low < high) {
                int middle = (low + high) >>> 1;
                if (entries.get(middle).departure >= time) { low = middle + 1; }
                else { high = middle; }
            }
            if (low == 0) { return null; }
            var entry = entries.get(low - 1);
            return entry.first.leg().runId().equals(excludedRun) ? entry.second : entry.first;
        }
    }
}
