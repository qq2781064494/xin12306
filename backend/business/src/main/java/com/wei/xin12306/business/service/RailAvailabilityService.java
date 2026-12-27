package com.wei.xin12306.business.service;

import com.wei.xin12306.business.enums.SeatTypeEnum;
import com.wei.xin12306.business.enums.SeatColEnum;
import com.wei.xin12306.business.service.journey.JourneyModel.Ticket;
import com.wei.xin12306.business.service.journey.JourneyRepository;
import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

import java.time.*;
import java.util.*;

import static com.wei.xin12306.business.service.SeatCapacityCheck.*;

/** 依据已生成的运行图与数据库一致读检查库存。所有查询共享已有票务库，不加排他锁、不预留。 */
@Service
public class RailAvailabilityService {
    private final JdbcTemplate jdbc;
    private final JourneyRepository tickets;
    private final TimetableBatchService batch;
    private final Clock clock;

    @Autowired
    public RailAvailabilityService(JdbcTemplate jdbc, JourneyRepository tickets, TimetableBatchService batch) {
        this(jdbc, tickets, batch, Clock.system(TimetableTime.ZONE));
    }

    RailAvailabilityService(JdbcTemplate jdbc, JourneyRepository tickets, TimetableBatchService batch, Clock clock) {
        this.jdbc = jdbc;
        this.tickets = tickets;
        this.batch = batch;
        this.clock = clock;
    }

    public record WindowQuery(@NotNull @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate date,
                              @Size(min = 1, max = 20) String start, @Size(min = 1, max = 20) String end,
                              @Pattern(regexp = "[A-Z]?[0-9]{1,5}") String trainCode) {
        @AssertTrue public boolean isIntervalValid() {
            return start == null && end == null || start != null && end != null && !start.isBlank()
                    && !end.isBlank() && !start.equals(end);
        }
    }

    public record Window(String status, String businessDate, String windowStart, String windowEnd,
                         String generatedStart, String generatedEnd, String lastGeneratedAt, String nextCheckAt) { }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
    public Window window(WindowQuery query) {
        var now = ZonedDateTime.now(clock);
        var today = now.toLocalDate();
        var end = today.plusDays(batch.horizonDays() - 1L);
        // 日批按始发日生成；中途站可有次日上车的已生成记录。区分计划窗口和实际覆盖。
        var bounds = jdbc.queryForObject("""
                SELECT MIN(departure_date),MAX(departure_date) FROM daily_train_ticket WHERE departure_date>=?
                """, (rs, row) -> new LocalDate[]{rs.getObject(1, LocalDate.class), rs.getObject(2, LocalDate.class)}, today);
        var args = new ArrayList<Object>(List.of(query.date(), query.date()));
        String sql = """
                SELECT COUNT(*),MAX(t.create_time)
                FROM daily_train_ticket t JOIN daily_train d ON t.`date`=d.`date` AND t.train_code=d.code
                WHERE (t.departure_date=? OR (t.departure_date IS NULL AND t.`date`=?))
                """;
        if (query.start() != null) {
            sql += " AND t.`start`=? AND t.`end`=?";
            args.add(query.start());
            args.add(query.end());
        }
        if (query.trainCode() != null) {
            sql += " AND t.train_code=?";
            args.add(query.trainCode());
        }
        record Generation(int count, String at) { }
        var generated = jdbc.queryForObject(sql, (rs, n) -> {
            var time = rs.getObject(2, LocalDateTime.class);
            return new Generation(rs.getInt(1), time == null ? null : time.atZone(TimetableTime.ZONE).toOffsetDateTime().toString());
        }, args.toArray());
        String status;
        if (query.date().isBefore(today)) { status = "OUTSIDE_WINDOW"; }
        else if (generated.count > 0) { status = "READY"; }
        else if (query.date().isAfter(end) && (bounds[1] == null || query.date().isAfter(bounds[1]))) {
            status = "OUTSIDE_WINDOW";
        } else {
            status = templateStatus(query);
        }
        ZonedDateTime next = null;
        if (!query.date().isBefore(today) && !"READY".equals(status) && !"NOT_COVERED".equals(status)) {
            var candidate = query.date().minusDays(batch.horizonDays() - 1L).atStartOfDay(TimetableTime.ZONE).minusSeconds(1);
            next = batch.nextRunAfter(candidate.isAfter(now) ? candidate : now);
        }
        return new Window(status, today.toString(), today.toString(), end.toString(),
                Objects.toString(bounds[0], null), Objects.toString(bounds[1], null), generated.at,
                next == null ? null : next.toOffsetDateTime().toString());
    }

    private String templateStatus(WindowQuery query) {
        // 空模板库不能作为“样本不覆盖”的依据。只对指定方向和车次检查模板。
        if (!Boolean.TRUE.equals(jdbc.queryForObject("SELECT EXISTS(SELECT 1 FROM train)", Boolean.class))) {
            return "UNKNOWN";
        }
        var args = new ArrayList<>();
        String sql = "SELECT EXISTS(SELECT 1 FROM train t";
        if (query.start() != null) {
            sql += " JOIN train_station a ON a.train_code=t.code AND a.name=?"
                    + " JOIN train_station b ON b.train_code=t.code AND b.name=? AND a.`index`<b.`index`";
            args.add(query.start());
            args.add(query.end());
        }
        if (query.trainCode() != null) {
            sql += " WHERE t.code=?";
            args.add(query.trainCode());
        }
        return Boolean.TRUE.equals(jdbc.queryForObject(sql + ")", Boolean.class, args.toArray()))
                ? "PENDING_GENERATION" : "NOT_COVERED";
    }

    public record Demand(@NotNull @Pattern(regexp = "[1-9][0-9]{0,18}") String ticketId,
                         @NotNull @Pattern(regexp = "[1-5]") String seatType, @Min(1) @Max(5) int quantity) { }
    public record Combination(@NotEmpty @Size(max = 10) List<@Valid @NotNull Demand> demands) {
        @AssertTrue public boolean isQuantityValid() {
            return demands != null && demands.stream().filter(Objects::nonNull).mapToInt(Demand::quantity).sum() <= 10;
        }
    }
    public record Check(@NotEmpty @Size(max = 3) List<@NotNull @Valid Combination> combinations) { }
    public record Fact(String ticketId, String runDate, String trainCode, String start, String end,
                       int startIndex, int endIndex, String departureDateTime, String arrivalDateTime,
                       String seatType, int remaining, long unitPriceCents) { }
    public record Result(String status, String reason, Integer conflictFrom, Integer conflictTo, List<Fact> facts) { }
    private record Key(LocalDate date, String train, String seat) { }
    record Inventory(Map<Integer, Integer> adjacent, List<String> seats) { }

    public record SeatOptions(Result check, List<String> relativeColumns, List<Integer> relativeRows,
                              boolean webPreferenceAllowed, String reason) { }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ, timeout = 6)
    public SeatOptions seatOptions(Demand demand) {
        Result result = check(new Check(List.of(new Combination(List.of(demand))))).get(0);
        if (!"FEASIBLE_AT_CHECK".equals(result.status())) {
            return new SeatOptions(result, List.of(), List.of(), false, "NOT_AVAILABLE");
        }
        // 复用出票校验的相对列。普通网页还要求一/二等座且余量至少 20 张，不能把物理座位暴露给调用端。
        var columns = SeatColEnum.getColsByType(demand.seatType()).stream().map(SeatColEnum::getCode).toList();
        var rows = columns.isEmpty() ? List.<Integer>of() : List.of(1, 2);
        String reason = columns.isEmpty() ? "BERTH_AUTO_ONLY"
                : !"1".equals(demand.seatType()) && !"2".equals(demand.seatType()) ? "WEB_AUTO_ONLY"
                : result.facts().get(0).remaining() < 20 ? "BELOW_WEB_THRESHOLD" : "RELATIVE_LAYOUT";
        return new SeatOptions(result, columns, rows, reason.equals("RELATIVE_LAYOUT"), reason);
    }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ, timeout = 6)
    public List<Result> check(Check request) {
        // 互斥组合共享同一版本的库存快照，但每次试配各用一份独立分配表。
        var ids = request.combinations.stream().flatMap(c -> c.demands.stream())
                .map(d -> Long.valueOf(d.ticketId)).distinct().toList();
        var fresh = tickets.verifySeated(ids);
        var cache = new HashMap<Key, Inventory>();
        long now = clock.instant().getEpochSecond();
        return request.combinations.stream().map(c -> inspect(c, fresh, cache, now)).toList();
    }

    private Result inspect(Combination combination, Map<Long, Ticket> fresh, Map<Key, Inventory> cache, long now) {
        var facts = new ArrayList<Fact>();
        var grouped = new LinkedHashMap<Key, List<Need>>();
        for (Demand demand : combination.demands) {
            var ticket = fresh.get(Long.valueOf(demand.ticketId));
            if (ticket == null || ticket.from() < 1 || ticket.to() <= ticket.from() || ticket.to() > 512
                    || ticket.arrival() <= ticket.departure()) {
                return new Result("UNVERIFIED", "MISSING_INSTANCE", null, null, List.of());
            }
            if (ticket.departure() * 60 <= now) {
                return new Result("INFEASIBLE", "DEPARTED", ticket.from(), ticket.to(), List.of());
            }
            var offer = ticket.offers().stream().filter(o -> demand.seatType.equals(o.code())).findFirst().orElse(null);
            if (offer == null || offer.price() == null || offer.price().signum() <= 0 || offer.remaining() < 0) {
                return new Result("UNVERIFIED", "MISSING_OFFER", null, null, List.of());
            }
            var key = new Key(ticket.runDate(), ticket.trainCode(), demand.seatType);
            grouped.computeIfAbsent(key, ignored -> new ArrayList<>()).add(
                    new Need(ticket.from(), ticket.to(), demand.quantity, offer.remaining()));
            facts.add(new Fact(demand.ticketId, ticket.runDate().toString(), ticket.trainCode(),
                    ticket.start(), ticket.end(), ticket.from(), ticket.to(), at(ticket.departure()), at(ticket.arrival()),
                    demand.seatType, offer.remaining(), offer.price().movePointRight(2).longValueExact()));
        }
        Verdict verdict = Verdict.yes();
        for (var entry : grouped.entrySet()) {
            var inventory = cache.computeIfAbsent(entry.getKey(), k -> inventory(k.date, k.train, k.seat));
            var result = verify(entry.getValue(), inventory.adjacent, inventory.seats);
            if (!"FEASIBLE_AT_CHECK".equals(result.status())) { verdict = result; }
            if ("INFEASIBLE".equals(verdict.status())) { break; }
        }
        return new Result(verdict.status(), verdict.reason(), verdict.conflictFrom(), verdict.conflictTo(), facts);
    }

    private static String at(long minute) {
        return Instant.ofEpochSecond(minute * 60).atZone(TimetableTime.ZONE).toOffsetDateTime().toString();
    }

    Inventory inventory(LocalDate date, String train, String seatType) {
        // 库存列只能取业务席别枚举中的固定名称，站名、车次及日期全用绑定参数。
        String column = Objects.requireNonNull(SeatTypeEnum.getEnumByCode(seatType)).name().toLowerCase(Locale.ROOT);
        var adjacent = new HashMap<Integer, Integer>();
        jdbc.query("SELECT start_index," + column + " FROM daily_train_ticket"
                        + " WHERE `date`=? AND train_code=? AND end_index=start_index+1",
                rs -> {
                    int index = rs.getInt(1);
                    Integer remaining = rs.getObject(2, Integer.class);
                    if (adjacent.containsKey(index) || remaining == null) { adjacent.put(index, -1); }
                    else { adjacent.put(index, remaining); }
                }, date, train);
        var seats = jdbc.queryForList("SELECT sell FROM daily_train_seat WHERE `date`=? AND train_code=? AND seat_type=?"
                + " LIMIT " + (MAX_SEATS + 1), String.class, date, train, seatType);
        return new Inventory(adjacent, seats);
    }
}
