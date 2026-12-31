package com.wei.xin12306.business.service.journey;

import com.wei.xin12306.business.req.JourneyQueryReq;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.time.*;
import java.util.*;

import static com.wei.xin12306.business.service.journey.JourneyModel.*;
import static org.junit.jupiter.api.Assertions.assertEquals;

/** 显式运行的服务层基准。保留每次候选复核和响应构造，以内存仓储代替 JDBC，不含 HTTP。 */
class JourneyQueryBenchmark {
    @Test
    void repeatedQueriesWithinOneSnapshot() {
        // 沿用原始 CSA 扫描基准的 25,000 趟两段车；完整区间必须也有票。
        var day = LocalDate.now(ZoneId.of("Asia/Shanghai")).plusDays(1);
        var tickets = new ArrayList<Ticket>();
        for (int run = 0; run < 25_000; run++) {
            var code = "G" + run;
            var hub = "Hub" + run % 300;
            long start = JourneyRepository.minute(day, LocalTime.MIN) + 300 + run % 1000;
            var offers = List.of(new Offer("2", "Seat", 3, BigDecimal.TEN), new Offer("WZ", "Standing", 2, BigDecimal.ONE));
            tickets.add(new Ticket(3L * run, day + "/" + code, day, code, "G", "A", hub, 1, 2, start, start + 40, offers));
            tickets.add(new Ticket(3L * run + 1, day + "/" + code, day, code, "G", hub, "B", 2, 3, start + 45, start + 85, offers));
            tickets.add(new Ticket(3L * run + 2, day + "/" + code, day, code, "G", "A", "B", 1, 3, start, start + 85, offers));
        }
        var current = new Snapshot(1, Instant.now(), tickets);
        var index = new TimetableIndexService(null, null) {
            @Override public Snapshot snapshot() { return current; }
        };
        var repository = new JourneyRepository(null) {
            int calls;
            @Override public Map<Long, Ticket> verify(Collection<Ticket> paths) {
                calls++;
                var result = new HashMap<Long, Ticket>();
                for (var path : paths) { result.put(path.id(), current.tickets.get(path.id())); }
                return result;
            }
        };
        var service = new JourneyQueryService(index, new CsaJourneyPlanner(20), repository, 3);
        var request = new JourneyQueryReq();
        request.setStart("A");
        request.setEnd("B");
        request.setDate(day);
        var expected = service.query(request);
        assertEquals(20, expected.items().size());

        // 首次查询单列，同一版本连续请求的中位数不包含首次索引扫描。
        long[] nanos = new long[51];
        for (int i = -30; i < nanos.length; i++) {
            long start = System.nanoTime();
            var result = service.query(request);
            if (i >= 0) { nanos[i] = System.nanoTime() - start; }
            assertEquals(expected.items(), result.items());
        }
        assertEquals(82, repository.calls);
        Arrays.sort(nanos);
        System.out.printf(Locale.ROOT, "Journey query: first=%.3fms p50=%.3fms p95=%.3fms%n",
                expected.elapsedMillis(), nanos[25] / 1e6, nanos[48] / 1e6);
    }
}
