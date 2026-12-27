package com.wei.xin12306.business.service;

import com.wei.xin12306.business.enums.ConfirmOrderStatusEnum;
import com.wei.xin12306.common.resp.PageResp;
import jakarta.validation.constraints.*;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

import java.time.*;
import java.util.*;

/** 只读取已落单的本人订单。历史票项可能缺少区间关联，保留原单而不猜测出发日。 */
@Service
public class MemberOrderReadService {
    private final JdbcTemplate jdbc;

    public MemberOrderReadService(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    public record Query(@Min(1) @Max(10000) int page, @Min(1) @Max(50) int size,
                        @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate fromDate,
                        @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate toDate,
                        @Pattern(regexp = "[A-Z]?[0-9]{1,5}") String trainCode,
                        @Pattern(regexp = "WAITING|PROCESSING|ISSUING|ISSUED|FAILED|NO_STOCK|CANCELED") String status) {
        @AssertTrue public boolean isRangeValid() {
            return fromDate == null || toDate == null || !fromDate.isAfter(toDate);
        }
    }
    public record Order(String orderId, String runDate, String trainCode, String start, String end,
                        String departureDateTime, String arrivalDateTime, String createdAt,
                        String orderState, boolean cancelEligible) { }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ, timeout = 6)
    public PageResp<Order> list(long memberId, Query query) {
        // count 与列表共用相同的强制主体过滤，既不查原始乘车人 JSON，也不根据同名同车推测历史订单。
        String sql = """
                FROM confirm_order o LEFT JOIN daily_train_ticket t
                  ON t.id=o.daily_train_ticket_id AND t.`date`=o.`date` AND t.train_code=o.train_code
                     AND t.`start`=o.`start` AND t.`end`=o.`end`
                WHERE o.member_id=?
                """;
        List<Object> args = new ArrayList<>();
        args.add(memberId);
        if (query.fromDate != null) { sql += " AND t.departure_date>=?"; args.add(query.fromDate); }
        if (query.toDate != null) { sql += " AND t.departure_date<=?"; args.add(query.toDate); }
        if (query.trainCode != null) { sql += " AND o.train_code=?"; args.add(query.trainCode); }
        if (query.status != null) {
            String code = Arrays.stream(ConfirmOrderStatusEnum.values()).map(ConfirmOrderStatusEnum::getCode)
                    .filter(c -> query.status.equals(BookingLedger.orderState(c))).findFirst().orElseThrow();
            sql += " AND o.status=?";
            args.add(code);
        }
        var page = new PageResp<Order>();
        page.setTotal(jdbc.queryForObject("SELECT COUNT(*) " + sql, Long.class, args.toArray()));
        args.add(query.size);
        args.add((query.page - 1) * query.size);
        page.setList(jdbc.query("""
                SELECT o.id, o.`date`, o.train_code, o.`start`, o.`end`, o.create_time, o.status,
                       t.departure_date, t.arrival_date, t.start_time, t.end_time
                """ + sql + " ORDER BY o.create_time DESC, o.id DESC LIMIT ? OFFSET ?", (rs, n) -> {
            String state = BookingLedger.orderState(rs.getString("status"));
            var created = rs.getObject("create_time", LocalDateTime.class);
            return new Order(rs.getString("id"), rs.getObject("date", LocalDate.class).toString(), rs.getString("train_code"),
                    rs.getString("start"), rs.getString("end"),
                    at(rs.getObject("departure_date", LocalDate.class), rs.getObject("start_time", LocalTime.class)),
                    at(rs.getObject("arrival_date", LocalDate.class), rs.getObject("end_time", LocalTime.class)),
                    created == null ? null : created.atZone(TimetableTime.ZONE).toOffsetDateTime().toString(),
                    state, "WAITING".equals(state));
        }, args.toArray()));
        return page;
    }

    private static String at(LocalDate date, LocalTime time) {
        return date == null || time == null ? null : date.atTime(time).atZone(TimetableTime.ZONE).toOffsetDateTime().toString();
    }
}
