package com.wei.xin12306.business.service;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.business.service.BookingIntentService.Prepare;
import com.wei.xin12306.business.service.BookingIntentService.Status;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Clock;
import java.time.Instant;
import java.util.Set;
import java.util.UUID;
import java.util.function.Function;

/** 一个逻辑行程槽同时最多对应一个未决动作。只有明确关单后，下一次准备才释放旧槽。 */
@Repository
public class BookingLedger {
    /** 未知操作号与不属于登录会员的操作号使用同一种响应。 */
    public static final class Missing extends IllegalArgumentException {
        public Missing() { super("找不到该操作"); }
    }
    static final String PURCHASE = "PURCHASE", CANCEL = "CANCEL";
    static final String AWAITING = "AWAITING_CONFIRMATION", CONFIRMED = "CONFIRMED";
    private static final Set<String> CLOSED = Set.of("ISSUED", "FAILED", "NO_STOCK", "CANCELED");
    private static final Set<String> STOPPED = Set.of("REJECTED", "EXPIRED", "CANCEL_DENIED", "ADMISSION_BUSY");
    private final JdbcTemplate jdbc;
    private final ObjectMapper json;
    private final TransactionTemplate tx;
    private final Clock clock;

    @Autowired
    BookingLedger(JdbcTemplate jdbc, ObjectMapper json, PlatformTransactionManager manager) {
        this(jdbc, json, manager, Clock.systemUTC());
    }

    BookingLedger(JdbcTemplate jdbc, ObjectMapper json, PlatformTransactionManager manager, Clock clock) {
        this.jdbc = jdbc;
        this.json = json;
        this.clock = clock;
        tx = new TransactionTemplate(manager);
        tx.setIsolationLevel(TransactionDefinition.ISOLATION_READ_COMMITTED);
    }

    record Body(Prepare purchase, String departureDateTime, String arrivalDateTime) { }
    record Row(long member, String operation, String kind, String intent, String slot, String digest,
               Body body, String requestHash, String state, String mode, String requestId, String orderId,
               String proofHash, long proofUntil, long expires, long revision) {
        boolean prepared() { return AWAITING.equals(state) || CONFIRMED.equals(state); }
        void requireIntent(String id) {
            if (!intent.equals(id)) { throw new Missing(); }
        }
    }

    private Row row(ResultSet rs, int n) throws SQLException {
        try {
            return new Row(rs.getLong("member_id"), rs.getString("operation_id"), rs.getString("kind"),
                    rs.getString("intent_id"), rs.getString("slot_id"), rs.getString("content_hash"),
                    json.readValue(rs.getString("body"), Body.class), rs.getString("request_hash"),
                    rs.getString("state"), rs.getString("mode"), rs.getString("request_id"),
                    rs.getString("order_id"), rs.getString("proof_hash"), rs.getLong("proof_until"),
                    rs.getLong("expires_at"), rs.getLong("revision"));
        } catch (JsonProcessingException invalid) {
            throw new IllegalStateException("意图快照不可读取");
        }
    }

    private Row find(String where, Object... args) {
        return jdbc.query("SELECT * FROM booking_operation WHERE member_id=? AND " + where,
                this::row, args).stream().findFirst().orElse(null);
    }

    Row load(long member, String operation) {
        return required(find("operation_id=?", member, operation));
    }

    Row purchase(long member, String orderId) {
        return required(find("kind='PURCHASE' AND order_id=?", member, orderId));
    }

    private Row required(Row value) {
        if (value == null) { throw new Missing(); }
        return value;
    }

    <T> T locked(long member, String operation, Function<Row, T> action) {
        return tx.execute(ignored -> action.apply(required(find("operation_id=? FOR UPDATE", member, operation))));
    }

    Status existing(long member, String operation, String kind, String digest) {
        Row old = find("operation_id=?", member, operation);
        if (old == null) { return null; }
        if (!kind.equals(old.kind) || !digest.equals(old.digest)) {
            throw new IllegalArgumentException("同一操作号不能更换内容或用途");
        }
        return status(old);
    }

    Status open(long member, String operation, String kind, String slot, String digest, Body body,
                String requestHash, String orderId, long expiresAt) {
        String encoded;
        try {
            encoded = json.writeValueAsString(body);
        } catch (JsonProcessingException invalid) {
            throw new IllegalArgumentException("无法生成意图快照");
        }
        try {
            tx.executeWithoutResult(ignored -> {
                Row old = find("kind=? AND active_slot=? FOR UPDATE", member, kind, slot);
                if (old != null) {
                    if (old.operation.equals(operation)) { return; }
                    Status checked = status(old);
                    if (!(CANCEL.equals(kind) ? checked.operationTerminal() : checked.safeToRebook())) {
                        throw new IllegalArgumentException("同一行程存在未决操作或已购票，请先核对原单");
                    }
                    // 过期或租约恢复产生的拒绝此前只在查询时投影；释放槽时把结论同时封存。
                    boolean seal = old.orderId == null || "EXPIRED".equals(checked.businessState());
                    jdbc.update("""
                            UPDATE booking_operation SET active_slot=NULL,proof_hash=NULL,proof_until=NULL,
                              state=?,revision=?,updated_at=NOW(3) WHERE intent_id=?
                            """, seal ? checked.businessState() : old.state,
                            seal ? checked.version() : old.revision, old.intent);
                }
                jdbc.update("""
                        INSERT INTO booking_operation(member_id,operation_id,kind,intent_id,slot_id,active_slot,
                          content_hash,body,request_hash,state,order_id,expires_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                        """, member, operation, kind, UUID.randomUUID().toString().replace("-", ""), slot, slot,
                        digest, encoded, requestHash, AWAITING, orderId, expiresAt);
            });
        } catch (DataIntegrityViolationException concurrent) {
            if (!(concurrent instanceof DuplicateKeyException)
                    && !(concurrent.getMostSpecificCause() instanceof SQLException sql && sql.getErrorCode() == 1062)) {
                throw concurrent;
            }
            // 并发插入空槽，以数据库唯一键裁决。失败事务回滚后再读取获胜者。
            Status winner = existing(member, operation, kind, digest);
            if (winner == null) { throw new IllegalArgumentException("行程槽已占用"); }
            return winner;
        }
        return existing(member, operation, kind, digest);
    }

    void confirm(Row row, String proofHash, long until) {
        jdbc.update("""
                UPDATE booking_operation SET state='CONFIRMED',proof_hash=?,proof_until=?,
                  revision=revision+1,updated_at=NOW(3) WHERE intent_id=?
                """, proofHash, until, row.intent);
    }

    void claim(Row row, String mode, String request) {
        // 先提交发送许可及最终请求键；一旦发送可能已经发生，重启后只读原编号。
        int changed = jdbc.update("""
                UPDATE booking_operation SET state='SUBMITTING',mode=?,request_id=?,proof_hash=NULL,
                  proof_until=NULL,revision=revision+1,updated_at=NOW(3)
                WHERE intent_id=? AND revision=? AND state='CONFIRMED'
                """, mode, request, row.intent, row.revision);
        if (changed != 1) { throw new IllegalArgumentException("意图已变化"); }
    }

    void acknowledge(String intent, String state) {
        // 队列异步回调可能晚于消费事务，只能更新尚未看到消费结果的记录。
        jdbc.update("""
                UPDATE booking_operation SET state=?,revision=revision+1,updated_at=NOW(3)
                WHERE intent_id=? AND state='SUBMITTING'
                """, state, intent);
    }

    /** 直接投影原订单。不因入队、排队数为零或找不到回执而推定已出票或可以另购。 */
    Status status(Row row) {
        long now = clock.millis();
        if (row.prepared() && row.expires <= now) {
            // 首次读取与投影之间可能已有线程领取执行权甚至完成购票。只有在同一把提交锁下
            // 重新核对后才可返回允许重购的 EXPIRED；正常轮询和已经受理的读取不加锁。
            return locked(row.member, row.operation, latest -> project(latest, clock.millis()));
        }
        return project(row, now);
    }

    private Status project(Row row, long now) {
        String state = row.state;
        String order = null;
        long version = row.revision;
        if (row.prepared() && row.expires <= now) {
            state = "EXPIRED";
            version++;
        } else if (CONFIRMED.equals(state) && row.proofUntil <= now) {
            state = AWAITING;
        } else if ("SUBMITTING".equals(state)) {
            state = "RECONCILING";
        }
        if ("QUEUED".equals(row.mode) && ("QUEUED".equals(state) || "RECONCILING".equals(state))) {
            // 原准入租约恢复服务可在消费前写下唯一拒绝回执。该回执阻止迟到消费成单。
            boolean rejected = Boolean.TRUE.equals(jdbc.queryForObject("""
                    SELECT EXISTS(SELECT 1 FROM queued_order_request WHERE request_id=? AND member_id=?
                    AND status='REJECTED' AND completed_at IS NOT NULL AND order_id IS NULL)
                    """, Boolean.class, row.requestId, row.member));
            if (rejected) { state = "REJECTED"; version++; }
        }
        Prepare req = row.body.purchase;
        if (row.orderId != null) {
            // 一个语句取得同一快照，避免订单已写失败而仍待出票或补偿时过早宣告终态。
            order = jdbc.query("""
                    SELECT c.status,t.delivery_state FROM confirm_order c
                    LEFT JOIN ticket_outbox t ON t.order_id=c.id
                    WHERE c.member_id=? AND c.id=? AND c.daily_train_ticket_id=?
                    """, rs -> rs.next() ? projectedOrder(rs.getString(1), rs.getString(2)) : "NEEDS_REVIEW",
                    row.member, row.orderId, req.ticketId());
            if (PURCHASE.equals(row.kind)) {
                state = order;
                // 原服务可能跳过处理中直接出票。用阶段而非回执抵达顺序构造单调的读取版本。
                version += switch (order) {
                    case "WAITING" -> 1;
                    case "PROCESSING" -> 2;
                    case "ISSUING", "NEEDS_REVIEW" -> 3;
                    default -> 4;
                };
            }
        }
        boolean terminal = CLOSED.contains(state) || STOPPED.contains(state);
        boolean safe = PURCHASE.equals(row.kind) && terminal && !"ISSUED".equals(state);
        return new Status(row.operation, row.intent, req.slotId(), row.kind, state, order, version, row.mode,
                row.requestId, row.orderId, terminal, order != null && CLOSED.contains(order), safe,
                "WAITING".equals(order), Instant.ofEpochMilli(row.expires).toString(),
                req.unitPriceCents(), Math.multiplyExact(req.unitPriceCents(), req.passengerIds().size()),
                req.ticketId(), req.runDate(), req.trainCode(), req.start(), req.end(), req.seatType(),
                req.passengerIds().size(), row.body.departureDateTime, row.body.arrivalDateTime);
    }

    private static String projectedOrder(String code, String delivery) {
        // 未进入出票流程的失败没有 outbox。存在投递记录时，订单及投递状态必须互相印证。
        if (delivery == null) { return orderState(code); }
        boolean consistent = switch (code) {
            case "W" -> "PENDING".equals(delivery);
            case "S" -> "SENT".equals(delivery);
            case "F" -> "COMPENSATED".equals(delivery);
            default -> false;
        };
        return consistent ? orderState(code) : "NEEDS_REVIEW";
    }

    /** 本人订单与稳定操作使用同一状态投影。 */
    static String orderState(String code) {
        return switch (code) {
            case "I" -> "WAITING";
            case "P" -> "PROCESSING";
            case "W" -> "ISSUING";
            case "S" -> "ISSUED";
            case "F" -> "FAILED";
            case "E" -> "NO_STOCK";
            case "C" -> "CANCELED";
            default -> "NEEDS_REVIEW";
        };
    }
}
