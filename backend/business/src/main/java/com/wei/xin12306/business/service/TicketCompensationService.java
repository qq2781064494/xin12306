package com.wei.xin12306.business.service;

import com.wei.xin12306.common.req.MemberTicketBatchReq;
import jakarta.annotation.Resource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Objects;

/** Reclaim only a durably closed, unissued order; preserve adjacent reservations and rebuild inventory. */
@Service
public class TicketCompensationService {
    @Resource private JdbcTemplate jdbc;
    @Resource private SkTokenService skTokenService;

    @Transactional
    public void compensate(MemberTicketBatchReq batch) {
        var order = jdbc.queryForMap("SELECT status,date,train_code,daily_train_ticket_id,tickets FROM confirm_order WHERE id=? FOR UPDATE", batch.getOrderId());
        if ("F".equals(order.get("status"))) { return; }
        if (!"W".equals(order.get("status"))) { throw new IllegalStateException("Order is not awaiting issuance"); }
        var interval = jdbc.queryForMap("SELECT start_index,end_index FROM daily_train_ticket WHERE id=?", order.get("daily_train_ticket_id"));
        int start = ((Number) interval.get("start_index")).intValue();
        int end = ((Number) interval.get("end_index")).intValue();
        // Lock every seat before inventory rows, so the availability recomputation uses a stable train snapshot.
        var seats = jdbc.queryForList("SELECT id,carriage_index,`row`,col,seat_type,sell FROM daily_train_seat WHERE date=? AND train_code=? ORDER BY id FOR UPDATE",
                order.get("date"), order.get("train_code"));
        for (var ticket : batch.getTickets()) {
            var seat = seats.stream().filter(row -> ((Number) row.get("carriage_index")).intValue() == ticket.getCarriageIndex()
                    && row.get("row").equals(ticket.getSeatRow()) && row.get("col").equals(ticket.getSeatCol())).findFirst()
                    .orElseThrow(() -> new IllegalStateException("Reserved seat is missing"));
            String old = seat.get("sell").toString();
            if (start < 0 || end > old.length() || start >= end || old.substring(start, end).indexOf('0') >= 0) {
                throw new IllegalStateException("Reserved seat bitmap differs; compensation requires reconciliation");
            }
            char[] updated = old.toCharArray();
            Arrays.fill(updated, start, end, '0');
            String next = new String(updated);
            if (jdbc.update("UPDATE daily_train_seat SET sell=?,update_time=NOW(3) WHERE id=? AND sell=?", next, seat.get("id"), old) != 1) {
                throw new IllegalStateException("Seat changed during compensation");
            }
            seat.put("sell", next);
        }
        var inventory = jdbc.query("SELECT id,start_index,end_index FROM daily_train_ticket WHERE date=? AND train_code=? ORDER BY id FOR UPDATE",
                (rs, i) -> new Interval(rs.getLong(1), rs.getObject(2, Integer.class), rs.getObject(3, Integer.class)),
                order.get("date"), order.get("train_code"));
        rebuild(seats, inventory);
        jdbc.update("UPDATE confirm_order SET status='F',update_time=NOW(3) WHERE id=? AND status='W'", batch.getOrderId());
        skTokenService.refund(batch.getOrderId());
        jdbc.update("UPDATE ticket_outbox SET delivery_state='COMPENSATED' WHERE order_id=?", batch.getOrderId());
    }

    private record Interval(long id, int from, int to) { }

    private void rebuild(List<Map<String, Object>> seats, List<Interval> inventory) {
        if (inventory.isEmpty()) { return; }
        // sell 列最多 512 位。旧车次的位图可能长短不一，所有现存站对都必须能在最短位图中截取。
        int width = seats.stream().mapToInt(s -> s.get("sell").toString().length()).min().orElse(512);
        int[][][] counts = new int[width + 1][][];
        int[] firstEnd = new int[width + 1];
        Arrays.fill(firstEnd, width + 1);
        for (var row : inventory) {
            Objects.checkFromToIndex(row.from, row.to, width);
            if (counts[row.from] == null) { counts[row.from] = new int[5][width + 1]; }
            firstEnd[row.from] = Math.min(firstEnd[row.from], row.to);
        }
        for (var seat : seats) {
            String bits = seat.get("sell").toString();
            int type = -1, next = width;
            // 从右往左找第一处占用。只有能覆盖至少一个现存区间时才读取席别，与原补偿一致。
            for (int from = width; from >= 0; from--) {
                if (from < width && bits.charAt(from) == '1') { next = from; }
                if (next < firstEnd[from]) { continue; }
                if (type < 0) { type = Integer.parseInt(seat.get("seat_type").toString()) - 1; }
                counts[from][type][next]++;
            }
        }
        // [from,to) 连续空闲等价于 next >= to；后缀和一次算出该起站所有终点的余量。
        for (var byType : counts) {
            if (byType == null) { continue; }
            for (var ends : byType) {
                for (int to = width - 1; to >= 0; to--) { ends[to] += ends[to + 1]; }
            }
        }
        // 沿用锁定的主键顺序，只写存在的站对；五个席别依次为一等、二等、软卧、硬卧、硬座。
        jdbc.batchUpdate("UPDATE daily_train_ticket SET ydz=?,edz=?,rw=?,yw=?,yz=?,update_time=NOW(3) WHERE id=?",
                inventory, 256, (ps, row) -> {
                    for (int type = 0; type < 5; type++) { ps.setInt(type + 1, counts[row.from][type][row.to]); }
                    ps.setLong(6, row.id);
                });
    }
}
