package com.wei.xin12306.business.service;

import com.wei.xin12306.common.req.MemberTicketBatchReq;
import jakarta.annotation.Resource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.util.Arrays;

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
        var inventory = jdbc.queryForList("SELECT id,start_index,end_index FROM daily_train_ticket WHERE date=? AND train_code=? ORDER BY id FOR UPDATE",
                order.get("date"), order.get("train_code"));
        for (var row : inventory) {
            int from = ((Number) row.get("start_index")).intValue();
            int to = ((Number) row.get("end_index")).intValue();
            // 硬座编码为 5；补偿同一车次时也必须恢复该席别，不能因其他车厢有硬座而回滚。
            int[] counts = new int[5];
            for (var seat : seats) {
                String bitmap = seat.get("sell").toString();
                if (bitmap.substring(from, to).indexOf('1') < 0) {
                    int type = Integer.parseInt(seat.get("seat_type").toString());
                    counts[type - 1]++;
                }
            }
            jdbc.update("UPDATE daily_train_ticket SET ydz=?,edz=?,rw=?,yw=?,yz=?,update_time=NOW(3) WHERE id=?",
                    counts[0], counts[1], counts[2], counts[3], counts[4], row.get("id"));
        }
        jdbc.update("UPDATE confirm_order SET status='F',update_time=NOW(3) WHERE id=? AND status='W'", batch.getOrderId());
        skTokenService.refund(batch.getOrderId());
        jdbc.update("UPDATE ticket_outbox SET delivery_state='COMPENSATED' WHERE order_id=?", batch.getOrderId());
    }
}
