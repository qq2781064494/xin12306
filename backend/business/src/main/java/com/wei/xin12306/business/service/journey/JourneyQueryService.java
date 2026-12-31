package com.wei.xin12306.business.service.journey;

import com.wei.xin12306.business.req.JourneyQueryReq;
import com.wei.xin12306.business.resp.JourneyQueryResp;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.time.*;
import java.time.format.DateTimeFormatter;
import java.util.*;

import static com.wei.xin12306.business.service.journey.JourneyModel.*;
import static com.wei.xin12306.business.service.journey.JourneyRepository.minute;

@Service
public class JourneyQueryService {
    private static final ZoneId ZONE = ZoneId.of("Asia/Shanghai");
    private static final DateTimeFormatter TIME = DateTimeFormatter.ofPattern("HH:mm:ss");
    private final TimetableIndexService index;
    private final CsaJourneyPlanner planner;
    private final JourneyRepository inventory;
    private final int windowDays;

    public JourneyQueryService(TimetableIndexService index, CsaJourneyPlanner planner, JourneyRepository inventory,
            @Value("${railway.journey.window-days:3}") int windowDays) {
        if (windowDays < 1 || windowDays > 15) { throw new IllegalArgumentException("中转搜索窗口必须在1至15天之间"); }
        this.index = index;
        this.planner = planner;
        this.inventory = inventory;
        this.windowDays = windowDays;
    }

    public JourneyQueryResp query(JourneyQueryReq request) {
        long started = System.nanoTime();
        var now = ZonedDateTime.now(ZONE);
        if (request.getDate().isBefore(now.toLocalDate())) { throw new IllegalArgumentException("请选择今天或之后的乘车日期"); }
        if (request.getStart().equals(request.getEnd())) { throw new IllegalArgumentException("出发站和到达站不能相同"); }
        long start = minute(request.getDate(), LocalTime.MIN);
        if (request.getDate().equals(now.toLocalDate())) {
            start = Math.max(start, Math.floorDiv(now.toEpochSecond() + 59, 60));
        }
        long last = minute(request.getDate().plusDays(1), LocalTime.MIN) - 1;
        long until = minute(request.getDate().plusDays(windowDays), LocalTime.MIN);
        var query = new Query(request.getStart(), request.getEnd(), start, last, until,
                request.getTrainCategory(), request.getSeatPolicy(), request.getPassengers());
        Snapshot snapshot = index.snapshot();
        // limit 只影响展示；相同快照和完整查询条件可共用候选，库存仍逐请求复核。
        List<Path> paths = snapshot.candidates(planner, query);
        List<Path> verified = verify(paths, query, request.getLimit());
        if (verified.size() < Math.min(paths.size(), request.getLimit() + 1)) {
            // 售票可能发生在后台快照刷新之后。重载并重搜，避免仅删除最快无票路线而漏掉备选。
            snapshot = index.refresh();
            verified = verify(snapshot.candidates(planner, query), query, request.getLimit());
        }
        var items = verified.stream().limit(request.getLimit()).map(path -> response(path, query)).toList();
        return new JourneyQueryResp(items, verified.size() > request.getLimit(), at(until).toString(),
                snapshot.updatedAt.toString(), (System.nanoTime() - started) / 1_000_000.0);
    }

    private List<Path> verify(List<Path> paths, Query query, int limit) {
        // 批量复核展示候选。读取次数按候选批次增长，不随 CSA 扩展连接数量增长。
        var accepted = new ArrayList<Path>();
        for (int offset = 0; offset < paths.size() && accepted.size() <= limit; offset += 50) {
            var batch = paths.subList(offset, Math.min(paths.size(), offset + 50));
            var tickets = new LinkedHashMap<Long, Ticket>();
            for (var path : batch) {
                for (var leg = path; leg != null; leg = leg.next()) { tickets.put(leg.leg().id(), leg.leg()); }
            }
            var current = inventory.verify(tickets.values());
            for (var path : batch) {
                Path rebuilt = rebuild(path, current, query);
                if (rebuilt != null) { accepted.add(rebuilt); }
            }
        }
        accepted.sort(CsaJourneyPlanner.RECOMMENDATION);
        return accepted;
    }

    private Path rebuild(Path path, Map<Long, Ticket> current, Query query) {
        if (path == null) { return null; }
        Ticket ticket = current.get(path.leg().id());
        if (ticket == null || !sameSchedule(path.leg(), ticket)) { return null; }
        Offer offer = ticket.bestOffer(query.policy(), query.passengers());
        if (offer == null) { return null; }
        Path next = rebuild(path.next(), current, query);
        if (path.next() != null && next == null) { return null; }
        return Path.prepend(ticket, offer, next);
    }

    private static boolean sameSchedule(Ticket before, Ticket after) {
        return before.runId().equals(after.runId()) && before.from() == after.from() && before.to() == after.to()
                && before.departure() == after.departure() && before.arrival() == after.arrival()
                && before.trainType().equals(after.trainType())
                && before.start().equals(after.start()) && before.end().equals(after.end());
    }

    private JourneyQueryResp.Journey response(Path path, Query query) {
        var legs = new ArrayList<JourneyQueryResp.Leg>();
        long previousArrival = path.leg().departure();
        for (var node = path; node != null; node = node.next()) {
            var ticket = node.leg();
            var departure = at(ticket.departure());
            var arrival = at(ticket.arrival());
            legs.add(new JourneyQueryResp.Leg(Long.toString(ticket.id()), ticket.runDate().toString(),
                    ticket.trainCode(), ticket.trainType(), ticket.start(), ticket.end(), ticket.from(), ticket.to(),
                    departure.toLocalDate().toString(), arrival.toLocalDate().toString(),
                    departure.format(TIME), arrival.format(TIME), ticket.arrival() - ticket.departure(),
                    ticket.departure() - previousArrival, node.selected().code(),
                    ticket.available(query.policy(), query.passengers())));
            previousArrival = ticket.arrival();
        }
        return new JourneyQueryResp.Journey(path.key(), at(path.leg().departure()).toString(),
                at(path.arrival()).toString(), path.duration(), path.legCount() - 1, path.price(), legs);
    }

    private static OffsetDateTime at(long minute) {
        return Instant.ofEpochSecond(minute * 60).atOffset(ZoneOffset.ofHours(8));
    }
}
