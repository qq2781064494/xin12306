package com.wei.xin12306.business.service;

import com.alibaba.fastjson.JSON;
import com.wei.xin12306.business.domain.ConfirmOrder;
import com.wei.xin12306.business.domain.DailyTrainSeat;
import com.wei.xin12306.business.domain.DailyTrainTicket;
import com.wei.xin12306.business.mapper.DailyTrainSeatMapper;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.common.req.MemberTicketBatchReq;
import org.springframework.dao.TransientDataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;

import static com.wei.xin12306.business.config.AdmissionProfile.time;

/** Batches neighboring automatic single-ticket orders within the existing train work turn. */
@Service
public class BatchSeatReservationService {
    private final JdbcTemplate jdbc;
    private final TransactionTemplate transaction;
    private final DailyTrainSeatMapper seats;
    private final TicketOutboxService ticketOutbox;

    public BatchSeatReservationService(JdbcTemplate jdbc, TransactionTemplate transaction,
                                      DailyTrainSeatMapper seats,
                                      TicketOutboxService ticketOutbox) {
        this.jdbc = jdbc;
        this.transaction = transaction;
        this.seats = seats;
        this.ticketOutbox = ticketOutbox;
    }

    public boolean reserve(List<AutomaticOrder> orders) {
        try {
            time("seat.batch.reservation", orders.size(), () -> transaction.execute(status -> {
                reserveInTransaction(orders);
                // Keep commit timing separate from SQL and Hikari connection acquisition.
                com.wei.xin12306.business.config.AdmissionProfile.trackCommit("seat.batch.commit", orders.size());
                return null;
            }));
            return true;
        } catch (BatchConflict | TransientDataAccessException conflict) {
            // Roll back every write before falling back to the existing per-order outcome and retry rules.
            return false;
        }
    }

    private void reserveInTransaction(List<AutomaticOrder> orders) {
        var first = orders.get(0);
        var order = first.order();
        Object[] ids = orders.stream().map(item -> item.order().getId()).toArray();
        String idSet = tuples("?", ids.length);
        // The whole batch commits with its seat, inventory and outbox writes. Claim straight into W:
        // an intermediate P would be invisible outside this transaction and rewrite the status indexes twice.
        int claimed = time("seat.claim", orders.size(), () -> jdbc.update(
                "UPDATE confirm_order SET status='W',update_time=NOW(3) WHERE id IN (" + idSet
                        + ") AND status='I' ORDER BY id", ids));
        requireComplete(claimed, orders.size());

        var metadata = time("seat.route.metadata", () -> loadMetadata(order));
        DailyTrainTicket route = metadata.route();
        int from = route.getStartIndex();
        int to = route.getEndIndex();
        if (from < 0 || from >= to) { throw new BatchConflict(); }
        String seatType = first.ticket().getSeatTypeCode();
        var stations = metadata.stations();
        var candidates = findCandidates(route, seatType, stations, orders.size());
        requireComplete(candidates.size(), orders.size());

        Map<StockRange, Integer> quantities = new LinkedHashMap<>();
        List<SeatChange> changes = new ArrayList<>();
        List<Object> outbox = new ArrayList<>();
        for (int index = 0; index < orders.size(); index++) {
            DailyTrainSeat seat = candidates.get(index);
            String old = seat.getSell();
            if (old.length() < to || !old.substring(from, to).chars().allMatch(bit -> bit == '0')) {
                throw new BatchConflict();
            }
            char[] next = old.toCharArray();
            Arrays.fill(next, from, to, '1');
            changes.add(new SeatChange(seat.getId(), old, new String(next)));
            // Adjacent occupied segments bound the intervals whose availability actually changes.
            int minStart = old.lastIndexOf('1', from - 1) + 1;
            int nextOccupied = old.indexOf('1', to);
            int maxEnd = nextOccupied < 0 ? old.length() : nextOccupied;
            quantities.merge(new StockRange(minStart, maxEnd), 1, Integer::sum);

            AutomaticOrder item = orders.get(index);
            var payload = new MemberTicketBatchReq();
            payload.setOrderId(item.order().getId());
            payload.setTickets(List.of(AfterConfirmOrderService.ticketFor(item.order(), route, seat, item.ticket())));
            Collections.addAll(outbox, payload.getOrderId(), JSON.toJSONString(payload));
        }

        // Compare all seat bitmaps with their original values even if a train lock expires or compensation races.
        time("seat.bitmap", orders.size(), () -> updateBitmaps(changes));
        String stock = stockColumn(seatType);
        for (var group : quantities.entrySet()) {
            StockRange range = group.getKey();
            int quantity = group.getValue();
            int lowerStart = Math.max(stations.first(), range.minStart());
            int expected = 0;
            for (int start = lowerStart; start < to; start++) {
                expected += Math.max(0, range.maxEnd() - Math.max(from + 1, start + 1) + 1);
            }
            if (expected == 0) { throw new BatchConflict(); }
            // A conditional MySQL update locks and decrements in one step. A missing or depleted interval rolls back all changes.
            int updated = time("seat.inventory.update", quantity, () -> jdbc.update(
                    "UPDATE daily_train_ticket SET " + stock + "=" + stock + "-? WHERE date=? AND train_code=?"
                            + " AND start_index BETWEEN ? AND ? AND end_index BETWEEN ? AND ?"
                            + " AND start_index<end_index AND " + stock + ">=? ORDER BY id",
                    quantity, route.getDate(), route.getTrainCode(), lowerStart, to - 1, from + 1, range.maxEnd(), quantity));
            requireComplete(updated, expected);
        }
        time("seat.outbox", orders.size(), () -> {
            requireComplete(jdbc.update("INSERT INTO ticket_outbox(order_id,payload,next_attempt) VALUES "
                    + tuples("(?,?,NOW(3))", orders.size()), outbox.toArray()), orders.size());
            return null;
        });
        ticketOutbox.wakeAfterCommit();
    }

    private ReservationMetadata loadMetadata(ConfirmOrder order) {
        // Read the itinerary and station bounds together on the reservation transaction's connection.
        var rows = jdbc.query("""
                SELECT t.id,t.date,t.train_code,t.start,t.end,t.start_index,t.end_index,t.start_time,t.end_time,
                       bounds.first_station,bounds.last_station,bounds.station_count
                FROM daily_train_ticket t
                JOIN (
                    SELECT MIN(`index`) AS first_station,MAX(`index`) AS last_station,COUNT(*) AS station_count
                    FROM daily_train_station WHERE date=? AND train_code=?
                ) bounds ON bounds.station_count > 0
                WHERE t.id=? AND t.date=? AND t.train_code=? AND t.start=? AND t.end=?
                """, (rs, row) -> {
            var route = new DailyTrainTicket();
            route.setId(rs.getLong("id"));
            route.setDate(readTicketDate(rs, "date"));
            route.setTrainCode(rs.getString("train_code"));
            route.setStart(rs.getString("start"));
            route.setEnd(rs.getString("end"));
            route.setStartIndex(rs.getInt("start_index"));
            route.setEndIndex(rs.getInt("end_index"));
            route.setStartTime(readTicketDate(rs, "start_time"));
            route.setEndTime(readTicketDate(rs, "end_time"));
            return new ReservationMetadata(route, new StationRange(rs.getInt("first_station"),
                    rs.getInt("last_station"), rs.getInt("station_count")));
        }, order.getDate(), order.getTrainCode(), order.getDailyTrainTicketId(), order.getDate(),
                order.getTrainCode(), order.getStart(), order.getEnd());
        if (rows.isEmpty()) { throw new BatchConflict(); }
        return rows.get(0);
    }

    private static Date readTicketDate(ResultSet row, String column) throws SQLException {
        // Match the previous MyBatis Date mapping and keep millisecond values in durable ticket JSON.
        var value = row.getTimestamp(column);
        return value == null ? null : new Date(value.getTime());
    }

    private List<DailyTrainSeat> findCandidates(DailyTrainTicket route, String seatType, StationRange stations, int limit) {
        int from = route.getStartIndex();
        int to = route.getEndIndex();
        // Generated one-based routes leave bit zero unused. A whole-trip candidate has a fully clear bitmap.
        if (stations.first() == 1 && stations.last() == to && stations.count() == to && from == 1) {
            var indexed = time("seat.selection.indexed", limit, () -> seats.selectFullRouteAvailable(
                    route.getDate(), route.getTrainCode(), seatType, "0".repeat(to), limit));
            if (indexed.size() == limit) { return indexed; }
        }
        // The general availability check covers partial trips and older noncanonical bitmaps.
        return time("seat.selection", limit, () -> seats.selectFirstAvailable(route.getDate(), route.getTrainCode(),
                seatType, from + 1, to - from, List.of(), limit));
    }

    private int updateBitmaps(List<SeatChange> changes) {
        var first = changes.get(0);
        if (changes.stream().allMatch(change ->
                first.expected().equals(change.expected()) && first.next().equals(change.next()))) {
            // A uniform batch needs one compare value and one replacement, with the same affected-row check.
            List<Object> params = new ArrayList<>();
            params.add(first.next());
            changes.forEach(change -> params.add(change.id()));
            params.add(first.expected());
            int updated = jdbc.update("UPDATE daily_train_seat SET sell=?,update_time=NOW(3) WHERE id IN ("
                    + tuples("?", changes.size()) + ") AND sell=? ORDER BY id", params.toArray());
            requireComplete(updated, changes.size());
            return updated;
        }
        String cases = tuples("WHEN ? THEN ?", changes.size(), " ");
        List<Object> params = new ArrayList<>();
        changes.forEach(change -> Collections.addAll(params, change.id(), change.next()));
        changes.forEach(change -> params.add(change.id()));
        changes.forEach(change -> Collections.addAll(params, change.id(), change.expected()));
        int updated = jdbc.update("UPDATE daily_train_seat SET sell=CASE id " + cases
                        + " END,update_time=NOW(3) WHERE id IN (" + tuples("?", changes.size())
                        + ") AND sell=CASE id " + cases + " END ORDER BY id", params.toArray());
        requireComplete(updated, changes.size());
        return updated;
    }

    private static String stockColumn(String type) {
        return switch (type) {
            case "1" -> "ydz";
            case "2" -> "edz";
            case "3" -> "rw";
            case "4" -> "yw";
            case "5" -> "yz";
            default -> throw new BatchConflict();
        };
    }

    private static String tuples(String pattern, int count) {
        return tuples(pattern, count, ",");
    }

    private static String tuples(String pattern, int count, String separator) {
        return String.join(separator, Collections.nCopies(count, pattern));
    }

    private static void requireComplete(int actual, int expected) {
        if (actual != expected) { throw new BatchConflict(); }
    }

    record AutomaticOrder(ConfirmOrder order, ConfirmOrderTicketReq ticket) {
        static AutomaticOrder from(ConfirmOrder order) {
            List<ConfirmOrderTicketReq> tickets;
            try {
                tickets = JSON.parseArray(order.getTickets(), ConfirmOrderTicketReq.class);
            } catch (com.alibaba.fastjson.JSONException invalid) {
                // The normal per-order path owns bad-data retry and terminal-state handling.
                return null;
            }
            if (tickets == null || tickets.size() != 1 || tickets.get(0) == null) { return null; }
            var ticket = tickets.get(0);
            if (ticket.getSeat() != null && !ticket.getSeat().isBlank()) { return null; }
            return new AutomaticOrder(order, ticket);
        }

        boolean sharesRouteAndType(AutomaticOrder next) {
            return Objects.equals(order.getDailyTrainTicketId(), next.order.getDailyTrainTicketId())
                    && Objects.equals(order.getStart(), next.order.getStart())
                    && Objects.equals(order.getEnd(), next.order.getEnd())
                    && Objects.equals(ticket.getSeatTypeCode(), next.ticket.getSeatTypeCode());
        }
    }

    private record StockRange(int minStart, int maxEnd) { }
    private record StationRange(int first, int last, int count) { }
    private record ReservationMetadata(DailyTrainTicket route, StationRange stations) { }
    private record SeatChange(long id, String expected, String next) { }
    private static final class BatchConflict extends RuntimeException {
        BatchConflict() { super(null, null, false, false); }
    }
}
