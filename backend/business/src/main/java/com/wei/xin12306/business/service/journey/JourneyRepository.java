package com.wei.xin12306.business.service.journey;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalTime;
import java.time.ZoneOffset;
import java.util.*;

import static com.wei.xin12306.business.service.journey.JourneyModel.*;

/** SQL 只在快照加载和结果批量复核时执行，绝不放进 CSA 扩展循环。 */
@Repository
public class JourneyRepository {
    private static final String TICKET_SQL = """
            SELECT t.id,t.`date`,t.train_code,d.type,t.`start`,t.`end`,t.start_index,t.end_index,
                t.start_time,t.end_time,t.departure_date,t.arrival_date,
                t.ydz,t.ydz_price,t.edz,t.edz_price,t.rw,t.rw_price,t.yw,t.yw_price,t.yz,t.yz_price
            FROM daily_train_ticket t JOIN daily_train d ON d.`date`=t.`date` AND d.code=t.train_code
            """;
    private static final String STANDING_SQL = """
            SELECT `date`,train_code,segment_index,remaining FROM daily_train_standing_inventory
            """;
    private static final String[] CODES = {"1", "2", "3", "4", "5"};
    private static final String[] NAMES = {"一等座", "二等座", "软卧", "硬卧", "硬座"};
    private static final String[] COLUMNS = {"ydz", "edz", "rw", "yw", "yz"};
    private final JdbcTemplate jdbc;

    public JourneyRepository(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    public static String runId(LocalDate date, String code) { return date + "/" + code; }

    public static long minute(LocalDate date, LocalTime time) {
        // 使用明确的 UTC+8，将跨天、跨月、跨年的时间统一为整数分钟。
        return date.atTime(time).toEpochSecond(ZoneOffset.ofHours(8)) / 60;
    }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
    public Snapshot load(long version) {
        var standing = standing(null);
        var tickets = jdbc.query(TICKET_SQL + " WHERE COALESCE(t.arrival_date,t.`date`)>=CURRENT_DATE()",
                (rs, row) -> ticket(rs, standing));
        return new Snapshot(version, Instant.now(), tickets);
    }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
    public Map<Long, Ticket> verify(Collection<Ticket> candidates) {
        if (candidates.isEmpty()) { return Map.of(); }
        var ids = candidates.stream().map(Ticket::id).distinct().toList();
        var standing = standing(candidates.stream().map(Ticket::runId).distinct().toList());
        return readTickets(ids, standing, false);
    }

    /** 有座报价复核不选替代席别，也不能从旧记录中猜测实际上下车日或未知余量。 */
    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
    public Map<Long, Ticket> verifySeated(Collection<Long> ids) {
        if (ids.isEmpty()) { return Map.of(); }
        return readTickets(ids, Map.of(), true);
    }

    private Map<Long, Ticket> readTickets(Collection<Long> ids, Map<String, Map<Integer, Integer>> standing, boolean strict) {
        String placeholders = String.join(",", Collections.nCopies(ids.size(), "?"));
        var result = new HashMap<Long, Ticket>();
        jdbc.query(TICKET_SQL + " WHERE t.id IN (" + placeholders + ")", rs -> {
            if (strict) {
                if (rs.getDate("departure_date") == null || rs.getDate("arrival_date") == null
                        || rs.getTime("start_time").toLocalTime().getSecond() != 0
                        || rs.getTime("end_time").toLocalTime().getSecond() != 0) { return; }
                for (String column : COLUMNS) {
                    if (rs.getObject(column) == null || rs.getInt(column) < 0) { return; }
                }
            }
            var ticket = ticket(rs, standing);
            result.put(ticket.id(), ticket);
        }, ids.toArray());
        return result;
    }

    private Map<String, Map<Integer, Integer>> standing(List<String> runs) {
        var values = new HashMap<String, Map<Integer, Integer>>();
        String sql = STANDING_SQL;
        List<Object> parameters = new ArrayList<>();
        if (runs != null) {
            sql += " WHERE (`date`,train_code) IN (" + String.join(",", Collections.nCopies(runs.size(), "(?,?)")) + ")";
            for (String run : runs) {
                int separator = run.indexOf('/');
                parameters.add(run.substring(0, separator));
                parameters.add(run.substring(separator + 1));
            }
        } else {
            sql += " WHERE `date`>=DATE_SUB(CURRENT_DATE(), INTERVAL 14 DAY)";
        }
        jdbc.query(sql, rs -> {
            String run = runId(rs.getDate("date").toLocalDate(), rs.getString("train_code"));
            values.computeIfAbsent(run, key -> new HashMap<>())
                    .put(rs.getInt("segment_index"), Math.max(0, rs.getInt("remaining")));
        }, parameters.toArray());
        return values;
    }

    private Ticket ticket(ResultSet rs, Map<String, Map<Integer, Integer>> standing) throws SQLException {
        LocalDate runDate = rs.getDate("date").toLocalDate();
        String train = rs.getString("train_code");
        String run = runId(runDate, train);
        LocalDate departureDate = rs.getDate("departure_date") == null ? runDate : rs.getDate("departure_date").toLocalDate();
        LocalTime departureTime = rs.getTime("start_time").toLocalTime();
        LocalTime arrivalTime = rs.getTime("end_time").toLocalTime();
        LocalDate arrivalDate = rs.getDate("arrival_date") == null
                ? departureDate.plusDays(arrivalTime.isBefore(departureTime) ? 1 : 0)
                : rs.getDate("arrival_date").toLocalDate();
        int from = rs.getInt("start_index"), to = rs.getInt("end_index");
        var offers = new ArrayList<Offer>();
        BigDecimal standingPrice = null;
        for (int i = 0; i < COLUMNS.length; i++) {
            BigDecimal price = rs.getBigDecimal(COLUMNS[i] + "_price");
            offers.add(new Offer(CODES[i], NAMES[i], Math.max(0, rs.getInt(COLUMNS[i])), price));
            // 旧模板可能缺少标准基础席别价格，保留一个正值回退价格。
            if (price != null && price.signum() > 0 && (standingPrice == null || price.compareTo(standingPrice) < 0)) {
                standingPrice = price;
            }
        }
        // 高铁站票按二等座、普速站票按硬座基础价模拟，不能套用不存在的低价席别。
        String baseFare = TrainCategory.HIGH_SPEED.accepts(rs.getString("type")) ? "edz_price" : "yz_price";
        BigDecimal configuredBase = rs.getBigDecimal(baseFare);
        if (configuredBase != null && configuredBase.signum() > 0) { standingPrice = configuredBase; }
        int remaining = Integer.MAX_VALUE;
        var segments = standing.getOrDefault(run, Map.of());
        for (int segment = from; segment < to; segment++) {
            remaining = Math.min(remaining, segments.getOrDefault(segment, 0));
        }
        offers.add(new Offer("WZ", "无座", remaining == Integer.MAX_VALUE ? 0 : remaining, standingPrice));
        return new Ticket(rs.getLong("id"), run, runDate, train, rs.getString("type"),
                rs.getString("start"), rs.getString("end"), from, to,
                minute(departureDate, departureTime), minute(arrivalDate, arrivalTime), offers);
    }
}
