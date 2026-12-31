package com.wei.xin12306.business.service;

import com.alibaba.fastjson.JSON;
import com.wei.xin12306.business.feign.MemberFeign;
import com.wei.xin12306.common.req.MemberTicketBatchReq;
import com.wei.xin12306.common.req.MemberTicketDispatchReq;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicBoolean;

import static com.wei.xin12306.business.config.AdmissionProfile.time;

/** Durable at-least-once ticket delivery; the member receipt makes retries idempotent. */
@Service
public class TicketOutboxService {
    private static final Logger LOG = LoggerFactory.getLogger(TicketOutboxService.class);
    private final int batchSize;
    @Resource private JdbcTemplate jdbc;
    @Resource private MemberFeign member;
    @Resource private TransactionTemplate tx;
    @Resource private TicketCompensationService compensation;
    @Resource private ThreadPoolTaskExecutor ticketWorkers;
    @Resource private ThreadPoolTaskExecutor ticketDispatcher;
    private final Set<Long> dispatched = ConcurrentHashMap.newKeySet();
    private final AtomicBoolean scanQueued = new AtomicBoolean();
    @Value("${orders.max-ticket-attempts:5}")
    private int maxAttempts;
    @Value("${orders.ticket-delivery-commit-wakeup:false}")
    private boolean commitWakeup;

    // A full batch shares one lease transaction, one Member commit and one confirmation transaction.
    // The scan still sends partial batches immediately when fewer orders are ready.
    public TicketOutboxService(@Value("${orders.ticket-delivery-batch-size:32}") int batchSize) {
        if (batchSize < 1 || batchSize > MemberTicketDispatchReq.MAX_ORDERS) {
            throw new IllegalArgumentException("Invalid ticket delivery batch size");
        }
        this.batchSize = batchSize;
    }

    public void wakeAfterCommit() {
        if (!commitWakeup) { return; }
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            @Override
            public void afterCommit() {
                requestScan();
            }
        });
    }

    @Scheduled(fixedDelayString = "${orders.ticket-delivery-delay-ms:100}")
    public void poll() {
        if (commitWakeup) {
            requestScan();
        } else {
            deliver();
        }
    }

    void requestScan() {
        // 派发器只有一个工作线程和一个排队位；工作线程满载时仍由定时任务兜底。
        if (ticketWorkers.getActiveCount() >= ticketWorkers.getMaxPoolSize()
                || !scanQueued.compareAndSet(false, true)) { return; }
        try {
            ticketDispatcher.execute(() -> {
                // 开始扫描即释放排队位。读取快照后提交的新票可以触发一次补扫，多次通知仍合并。
                scanQueued.set(false);
                try {
                    deliver();
                } catch (RuntimeException error) {
                    LOG.warn("Ticket outbox scan will be retried", error);
                }
            });
        } catch (RejectedExecutionException shuttingDown) {
            scanQueued.set(false);
        }
    }

    private void deliver() {
        int freeWorkers = ticketWorkers.getMaxPoolSize() - ticketWorkers.getActiveCount();
        if (freeWorkers <= 0) { return; }
        // The secondary index appends the order ID primary key. Reading it in due-time order
        // lets LIMIT stop the scan early, even when many thousands of tickets are ready.
        var rows = time("ticket.dispatch.scan", () -> jdbc.query(
                "SELECT order_id,payload,attempts FROM ticket_outbox FORCE INDEX (pending_delivery)"
                        + " WHERE delivery_state='PENDING' AND sent_at IS NULL AND next_attempt<=NOW(3)"
                        + " ORDER BY next_attempt,order_id LIMIT ?",
                (rs, index) -> new Pending(rs.getLong("order_id"), rs.getString("payload"), rs.getInt("attempts")),
                freeWorkers * batchSize));
        List<Pending> batch = new ArrayList<>();
        for (Pending row : rows) {
            // Exhaustion keeps its existing per-order closure protocol and never joins a normal issuance batch.
            if (row.attempts() >= Math.max(1, maxAttempts)) {
                if (!submit(batch)) { return; }
                if (!submit(List.of(row))) { return; }
                batch.clear();
            } else {
                batch.add(row);
                if (batch.size() == batchSize) {
                    if (!submit(batch)) { return; }
                    batch.clear();
                }
            }
        }
        submit(batch);
    }

    private boolean submit(List<Pending> candidates) {
        List<Pending> rows = candidates.stream().filter(row -> dispatched.add(row.id())).toList();
        if (rows.isEmpty()) { return true; }
        try {
            ticketWorkers.execute(() -> {
                try {
                    if (rows.size() == 1) {
                        time("ticket.delivery", () -> deliverOne(rows.get(0)));
                    } else {
                        time("ticket.batch.delivery", rows.size(), () -> {
                            deliverBatch(rows);
                            return null;
                        });
                    }
                } catch (RuntimeException error) {
                    LOG.warn("Ticket delivery remains queued for {} orders", rows.size(), error);
                } finally {
                    rows.forEach(row -> dispatched.remove(row.id()));
                }
            });
            return true;
        } catch (RejectedExecutionException full) {
            rows.forEach(row -> dispatched.remove(row.id()));
            return false;
        }
    }

    private void deliverBatch(List<Pending> rows) {
        String placeholders = String.join(",", Collections.nCopies(rows.size(), "?"));
        Object[] ids = rows.stream().map(Pending::id).toArray();
        List<Object> keys = new ArrayList<>(List.of(ids));
        rows.forEach(row -> Collections.addAll(keys, row.id(), row.attempts()));
        boolean claimed = Boolean.TRUE.equals(time("ticket.batch.lease", rows.size(), () -> tx.execute(status -> {
            int updated = jdbc.update("UPDATE ticket_outbox SET next_attempt=DATE_ADD(NOW(3), INTERVAL 30 SECOND),"
                            + "attempts=attempts+1 WHERE delivery_state='PENDING' AND sent_at IS NULL AND next_attempt<=NOW(3)"
                            + " AND order_id IN (" + placeholders + ") AND (order_id,attempts) IN ("
                            + String.join(",", Collections.nCopies(rows.size(), "(?,?)")) + ") ORDER BY order_id",
                    keys.toArray());
            if (updated == rows.size()) { return true; }
            status.setRollbackOnly();
            return false;
        })));
        if (!claimed) { return; }

        try {
            var request = new MemberTicketDispatchReq(rows.stream().map(row -> parse(row.payload())).toList());
            var response = time("ticket.batch.member.rpc", rows.size(), () -> member.saveOrders(request));
            if (response == null || !response.isSuccess()) {
                throw new IllegalStateException("Member did not confirm ticket batch");
            }
        } catch (Exception failure) {
            // A timeout may still have committed in Member. Its per-order receipt safely resolves that ambiguity.
            LOG.warn("Retrying {} claimed tickets individually after batch delivery failure", rows.size(), failure);
            rows.forEach(this::deliverClaimed);
            return;
        }
        // After a Member ACK any Business failure leaves the lease durable, so another worker can reconcile it later.
        time("ticket.batch.complete", rows.size(), () -> {
            completeBatch(ids, placeholders);
            return null;
        });
    }

    private void deliverOne(Pending row) {
        // Claim after a worker starts. A crash or full executor leaves the durable row available for recovery.
        if (time("ticket.lease", () -> jdbc.update("UPDATE ticket_outbox SET next_attempt=DATE_ADD(NOW(3), INTERVAL 30 SECOND),attempts=attempts+1 "
                + "WHERE order_id=? AND delivery_state='PENDING' AND sent_at IS NULL AND next_attempt<=NOW(3) AND attempts=?",
                row.id(), row.attempts())) != 1) { return; }
        deliverClaimed(row);
    }

    private void deliverClaimed(Pending row) {
        long orderId = row.id();
        try {
            var batch = parse(row.payload());
            if (row.attempts() >= Math.max(1, maxAttempts)) {
                // Only the member service's durable closed receipt permits inventory compensation.
                var closed = member.closeUnissued(orderId);
                if (closed == null || !closed.isSuccess() || closed.getContent() == null) {
                    throw new IllegalStateException("Member closure not confirmed; stock remains reserved");
                }
                if (closed.getContent()) { completeIssued(orderId); }
                else { compensation.compensate(batch); }
                return;
            }
            var response = time("ticket.member.rpc", () -> member.saveBatch(batch));
            if (response == null || !response.isSuccess()) {
                throw new IllegalStateException("Member rejected ticket batch");
            }
            time("ticket.complete", () -> completeIssued(orderId));
        } catch (Exception e) {
            String error = e.toString();
            jdbc.update("UPDATE ticket_outbox SET last_error=? WHERE order_id=? AND sent_at IS NULL",
                    error.substring(0, Math.min(500, error.length())), orderId);
            LOG.error("Ticket delivery will retry for order {}", orderId, e);
        }
    }

    private static MemberTicketBatchReq parse(String payload) {
        return JSON.parseObject(payload, MemberTicketBatchReq.class);
    }

    private void completeBatch(Object[] ids, String placeholders) {
        tx.executeWithoutResult(status -> {
            // A successful conditional update already locks and validates every newly issued order.
            int updated = jdbc.update("UPDATE confirm_order SET status='S',update_time=NOW(3) WHERE id IN ("
                    + placeholders + ") AND status='W' ORDER BY id", ids);
            if (updated != ids.length) {
                // A replay may find an already-issued order. Any other state aborts the entire transaction.
                List<String> states = jdbc.queryForList("SELECT status FROM confirm_order WHERE id IN ("
                        + placeholders + ") ORDER BY id FOR UPDATE", String.class, ids);
                if (states.size() != ids.length || states.stream().anyMatch(state -> !"S".equals(state))) {
                    throw new IllegalStateException("Order cannot accept issuance confirmation");
                }
            }
            jdbc.update("UPDATE ticket_outbox SET sent_at=NOW(3),delivery_state='SENT',last_error=NULL WHERE order_id IN ("
                    + placeholders + ") AND delivery_state='PENDING' ORDER BY order_id", ids);
        });
    }

    /** Only an issued receipt can reach this transaction; protect against overwriting an unrelated terminal state. */
    private void completeIssued(long orderId) {
        tx.executeWithoutResult(status -> {
            // 主键更新成功即已持锁。状态为 CHAR(1)，避免 MySQL 忽略大小写而误认小写 w。
            int updated = jdbc.update("UPDATE confirm_order SET status='S',update_time=NOW(3) "
                    + "WHERE id=? AND ASCII(status)=ASCII('W')", orderId);
            if (updated != 1) {
                // 仅已成功的原单可重放；不刷新原出票时间，其他状态不能确认待办。
                String current = jdbc.queryForObject("SELECT status FROM confirm_order WHERE id=? FOR UPDATE", String.class, orderId);
                if (!"S".equals(current)) { throw new IllegalStateException("Order cannot accept issuance confirmation"); }
            }
            jdbc.update("UPDATE ticket_outbox SET sent_at=NOW(3),delivery_state='SENT',last_error=NULL WHERE order_id=?", orderId);
        });
    }

    private record Pending(long id, String payload, int attempts) { }
}
