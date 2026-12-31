package com.wei.xin12306.business.service;

import com.alibaba.fastjson.JSON;
import com.alibaba.fastjson.JSONObject;
import com.wei.xin12306.business.enums.ConfirmOrderStatusEnum;
import com.wei.xin12306.business.feign.MemberFeign;
import com.wei.xin12306.business.req.ConfirmOrderDoReq;
import com.wei.xin12306.business.service.QueuedAdmissionService.Command;
import com.wei.xin12306.common.req.PassengerOwnershipReq;
import com.wei.xin12306.common.util.SnowUtil;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import java.sql.SQLException;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.Semaphore;

import static com.wei.xin12306.business.config.AdmissionProfile.time;

@Service
@ConditionalOnProperty(name = "orders.queue.enabled", havingValue = "true")
public class QueuedAdmissionBatchService {
    private final JdbcTemplate jdbc;
    private final MemberFeign member;
    private final BeforeConfirmOrderService single;
    private final SkTokenService quota;
    private final TransactionTemplate tx;
    private final Semaphore databaseSlots;

    public QueuedAdmissionBatchService(JdbcTemplate jdbc, MemberFeign member, BeforeConfirmOrderService single,
                                       SkTokenService quota, PlatformTransactionManager transactionManager,
                                       @Value("${spring.datasource.hikari.maximum-pool-size:10}") int poolSize,
                                       @Value("${orders.queue.max-db-concurrency:7}") int maxDatabaseConcurrency) {
        if (maxDatabaseConcurrency < 1) {
            throw new IllegalArgumentException("orders.queue.max-db-concurrency must be positive");
        }
        this.jdbc = jdbc;
        this.member = member;
        this.single = single;
        this.quota = quota;
        tx = new TransactionTemplate(transactionManager);
        tx.setIsolationLevel(TransactionDefinition.ISOLATION_READ_COMMITTED);
        // MQ batches can arrive together. Leave up to three pool connections available for other stages.
        databaseSlots = new Semaphore(Math.min(maxDatabaseConcurrency, Math.max(1, poolSize - 3)), true);
    }

    public void accept(List<Command> commands) {
        if (commands.isEmpty()) { return; }
        Map<String, Command> unique = new LinkedHashMap<>();
        for (Command command : commands) {
            Command previous = unique.putIfAbsent(command.requestId(), command);
            if (previous != null && (previous.memberId() != command.memberId()
                    || !java.util.Objects.equals(previous.operationId(), command.operationId())
                    || !BeforeConfirmOrderService.requestHash(previous.order())
                    .equals(BeforeConfirmOrderService.requestHash(command.order())))) {
                throw new IllegalArgumentException("Inconsistent commands for one request ID");
            }
        }
        // A committed receipt is the replay authority even if Member is unavailable or the input data changed.
        Map<String, Long> receipts = new HashMap<>();
        withDatabaseSlot(() -> jdbc.query(
                "SELECT request_id,member_id FROM queued_order_request WHERE completed_at IS NOT NULL AND request_id IN ("
                        + repeat("?", unique.size(), ",") + ")", rs -> {
                    receipts.put(rs.getString("request_id"), rs.getLong("member_id"));
                }, unique.keySet().toArray()));
        List<Command> fresh = new ArrayList<>();
        for (Command command : unique.values()) {
            Long owner = receipts.get(command.requestId());
            if (owner == null) {
                fresh.add(command);
            } else if (owner != command.memberId()) {
                throw new IllegalArgumentException("Queued receipt belongs to another member");
            }
        }
        if (fresh.isEmpty()) { return; }
        // Passenger validation uses Member's HTTP endpoint and can run while database slots serve other batches.
        List<Prepared> prepared = time("queued.batch.member", fresh.size(), () -> prepare(fresh));
        withDatabaseSlot(() -> persistWithFallback(prepared));
    }

    private void withDatabaseSlot(Runnable work) {
        time("queued.db.slot_wait", () -> {
            try {
                databaseSlots.acquire();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException("Interrupted waiting to persist queued orders", interrupted);
            }
        });
        try {
            work.run();
        } finally {
            databaseSlots.release();
        }
    }

    private List<Prepared> prepare(List<Command> commands) {
        List<Prepared> prepared = new ArrayList<>();
        List<Prepared> checked = new ArrayList<>();
        List<PassengerOwnershipReq> ownership = new ArrayList<>();
        for (Command command : commands) {
            Prepared row = new Prepared(command);
            prepared.add(row);
            try {
                BeforeConfirmOrderService.validateOrderShape(command.order());
                ownership.add(BeforeConfirmOrderService.passengerOwnership(command.order().getTickets(), command.memberId()));
                checked.add(row);
            } catch (IllegalArgumentException invalid) {
                row.rejection = invalid.getMessage();
            }
        }
        if (!ownership.isEmpty()) {
            var response = member.validatePassengersBatch(ownership);
            if (response == null || !response.isSuccess() || response.getContent() == null
                    || response.getContent().size() != checked.size() || response.getContent().contains(null)) {
                throw new IllegalStateException("Incomplete passenger ownership response");
            }
            for (int i = 0; i < checked.size(); i++) {
                if (!response.getContent().get(i)) { checked.get(i).rejection = "乘客不属于当前会员"; }
            }
        }
        return prepared;
    }

    private void persistWithFallback(List<Prepared> rows) {
        try {
            time("queued.batch.transaction", rows.size(), () -> tx.execute(status -> {
                persist(rows);
                return null;
            }));
        } catch (PreferredBudgetUnavailable unavailable) {
            retrySmaller(rows);
        } catch (DataIntegrityViolationException conflict) {
            if (!(conflict.getMostSpecificCause() instanceof SQLException error) || error.getErrorCode() != 1062) {
                throw conflict;
            }
            retrySmaller(rows);
        }
    }

    private void retrySmaller(List<Prepared> rows) {
        // The failed transaction has released every lock. Isolate depleted shards and concurrent replays.
        if (rows.size() == 1) {
            Command command = rows.get(0).command;
            single.acceptQueued(command.order(), command.memberId(), command.requestId(), command.operationId());
            return;
        }
        int middle = rows.size() / 2;
        persistWithFallback(rows.subList(0, middle));
        persistWithFallback(rows.subList(middle, rows.size()));
    }

    private void persist(List<Prepared> rows) {
        Map<String, Train> intervals = validIntervals(rows);
        Map<Train, Map<Integer, Integer>> debits = new TreeMap<>();
        List<Object> events = new ArrayList<>(), orders = new ArrayList<>(), receipts = new ArrayList<>();
        for (Prepared row : rows) {
            Command command = row.command;
            ConfirmOrderDoReq request = command.order();
            String rejection = row.rejection;
            Train train = intervals.get(command.requestId());
            if (rejection == null && train == null) { rejection = "车次或区间参数不一致"; }
            if (rejection == null && !single.currentQuote(command.memberId(), command.operationId())) {
                rejection = "报价或行程已变更";
            }
            if (rejection == null) {
                int shard = SkTokenService.preferredShard(command.requestId());
                int quantity = request.getTickets().size();
                debits.computeIfAbsent(train, key -> new TreeMap<>()).merge(shard, quantity, Integer::sum);
                JSONObject event = new JSONObject();
                event.put("date", request.getDate());
                event.put("trainCode", request.getTrainCode());
                event.put("requestHash", BeforeConfirmOrderService.requestHash(request));
                add(events, row.orderId, command.memberId(), command.requestId(), event.toJSONString());
                add(orders, row.orderId, command.memberId(), request.getDate(), request.getTrainCode(), request.getStart(),
                        request.getEnd(), request.getDailyTrainTicketId(), ConfirmOrderStatusEnum.INIT.getCode(),
                        JSON.toJSONString(request.getTickets()), SkTokenService.allocation(shard, quantity));
            }
            add(receipts, command.requestId(), command.memberId(), rejection == null ? "ACCEPTED" : "REJECTED",
                    rejection == null ? row.orderId : null, rejection);
            // 按每条命令绑定，拆批/重试失败时和整批受理一起回滚，不能按数组位置猜订单。
            BookingReceipt.link(jdbc, command.operationId(), command.memberId(), command.requestId(),
                    request, "QUEUED", rejection == null ? row.orderId : null);
        }

        // Claim the request and insert the order before locking quota. A failed debit rolls
        // both writes back before the caller retries a smaller batch or borrows from other shards.
        insert("INSERT INTO order_acceptance(order_id,member_id,request_key,payload) VALUES ", "(?,?,?,?)", events, 4);
        insert("INSERT INTO confirm_order(id,member_id,date,train_code,`start`,`end`,daily_train_ticket_id,status,tickets,"
                        + "admission_shares,create_time,update_time) VALUES ", "(?,?,?,?,?,?,?,?,?,?,NOW(3),NOW(3))", orders, 10);
        // Keep train and shard order deterministic. Only the receipt write and commit follow the debit.
        time("queued.batch.quota", rows.size(), () -> {
            for (var debit : debits.entrySet()) {
                if (!quota.reservePreferredBatch(debit.getKey().date(), debit.getKey().code(), debit.getValue())) {
                    throw new PreferredBudgetUnavailable();
                }
            }
            return null;
        });
        insert("INSERT INTO queued_order_request(request_id,member_id,status,order_id,message,completed_at) VALUES ",
                "(?,?,?,?,?,NOW(3))", receipts, 5);
        // 只有成功扣减的车次需要处理，整批回滚或拆批时不会提前调度。
        debits.keySet().forEach(train -> single.wakeAfterCommit(TimetableTime.date(train.date()), train.code()));
    }

    private Map<String, Train> validIntervals(List<Prepared> rows) {
        List<Object> params = new ArrayList<>();
        for (Prepared row : rows) {
            if (row.rejection != null) { continue; }
            ConfirmOrderDoReq request = row.command.order();
            add(params, row.command.requestId(), request.getDailyTrainTicketId(), request.getDate(),
                    request.getTrainCode(), request.getStart(), request.getEnd());
        }
        Map<String, Train> matches = new HashMap<>();
        if (params.isEmpty()) { return matches; }
        // Keep validation collations, date conversion and interval checks identical to single admission.
        String inputs = repeat("SELECT ? request_id,? ticket_id,? ride_date,? code,? origin,? destination",
                params.size() / 6, " UNION ALL ");
        jdbc.query("SELECT x.request_id,t.date,t.train_code FROM (" + inputs + ") x JOIN daily_train_ticket t "
                        + "ON t.id=x.ticket_id AND t.date=DATE(x.ride_date) AND t.train_code=x.code "
                        + "AND t.`start`=x.origin AND t.`end`=x.destination AND t.start_index<t.end_index", rs -> {
                    matches.put(rs.getString("request_id"),
                            new Train(rs.getDate("date").toLocalDate(), rs.getString("train_code")));
                }, params.toArray());
        return matches;
    }

    private void insert(String prefix, String tuple, List<Object> values, int columns) {
        if (!values.isEmpty()) {
            int count = values.size() / columns;
            if (jdbc.update(prefix + repeat(tuple, count, ","), values.toArray()) != count) {
                throw new IllegalStateException("Incomplete queued admission insert");
            }
        }
    }

    private static void add(List<Object> list, Object... values) {
        Collections.addAll(list, values);
    }

    private static String repeat(String value, int count, String separator) {
        return String.join(separator, Collections.nCopies(count, value));
    }

    private static final class Prepared {
        final Command command;
        final long orderId = SnowUtil.getSnowflakeNextId();
        String rejection;

        Prepared(Command command) { this.command = command; }
    }

    private record Train(LocalDate date, String code) implements Comparable<Train> {
        @Override
        public int compareTo(Train other) {
            int byDate = date.compareTo(other.date);
            return byDate == 0 ? code.compareTo(other.code) : byDate;
        }
    }

    private static final class PreferredBudgetUnavailable extends RuntimeException {
        private PreferredBudgetUnavailable() { super(null, null, false, false); }
    }
}
