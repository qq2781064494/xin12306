package com.wei.xin12306.business.service;

import com.wei.xin12306.business.config.OrderWorkerConfiguration;
import org.h2.jdbcx.JdbcConnectionPool;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.dao.EmptyResultDataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.transaction.support.TransactionSynchronizationUtils;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class TicketOutboxServiceTest {
    private final ThreadPoolTaskExecutor dispatcher = mock(ThreadPoolTaskExecutor.class);
    private final ThreadPoolTaskExecutor workers = mock(ThreadPoolTaskExecutor.class);
    private final JdbcConnectionPool db = JdbcConnectionPool.create(
            "jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL;QUERY_STATISTICS=TRUE", "sa", "");
    private final JdbcTemplate jdbc = new JdbcTemplate(db);
    private final TransactionTemplate tx = new TransactionTemplate(new DataSourceTransactionManager(db));

    @AfterEach
    void clearSynchronization() {
        db.dispose();
        if (TransactionSynchronizationManager.isSynchronizationActive()) {
            TransactionSynchronizationManager.clearSynchronization();
        }
    }

    @Test
    void dispatchesOnlyAfterCommitAndCoalescesSignals() {
        var outbox = service();
        outbox.wakeAfterCommit();
        outbox.wakeAfterCommit();
        verifyNoInteractions(dispatcher);

        TransactionSynchronizationUtils.triggerAfterCommit();
        outbox.requestScan();
        verify(dispatcher).execute(any(Runnable.class));
    }

    @Test
    void rollbackDoesNotScheduleDispatch() {
        var outbox = service();
        outbox.wakeAfterCommit();
        TransactionSynchronizationUtils.triggerAfterCompletion(TransactionSynchronization.STATUS_ROLLED_BACK);
        verifyNoInteractions(dispatcher);
    }

    @Test
    void commitAfterFirstSnapshotQueuesExactlyOneFollowUp() throws Exception {
        // 用正式单线程派发器。第一次查询已读空后才提交新票，不能等下次定时任务才看到。
        var scan = new OrderWorkerConfiguration().ticketDispatcher();
        var snapshot = new CountDownLatch(1);
        var resume = new CountDownLatch(1);
        var calls = new AtomicInteger();
        var outbox = configured();
        jdbc.execute("CREATE TABLE ticket_outbox(order_id BIGINT, payload VARCHAR, attempts INT,"
                + " delivery_state VARCHAR, sent_at TIMESTAMP, next_attempt TIMESTAMP)");
        ReflectionTestUtils.setField(outbox, "ticketDispatcher", scan);
        ReflectionTestUtils.setField(outbox, "jdbc", new JdbcTemplate(db) {
            @Override
            public <T> List<T> query(String sql, RowMapper<T> mapper, Object... args) {
                // H2 不支持 MySQL 的 FORCE INDEX；保留实际查询、排序和限制条件。
                var rows = super.query(sql.replace(" FORCE INDEX (pending_delivery)", ""), mapper, args);
                if (calls.incrementAndGet() == 1) {
                    snapshot.countDown();
                    try {
                        assertTrue(resume.await(5, TimeUnit.SECONDS));
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        throw new AssertionError(e);
                    }
                }
                return rows;
            }
        });
        scan.initialize();
        try {
            outbox.poll();
            assertTrue(snapshot.await(5, TimeUnit.SECONDS));
            tx.executeWithoutResult(status -> {
                jdbc.update("INSERT INTO ticket_outbox VALUES(1,'{}',0,'PENDING',NULL,NOW(3))");
                outbox.wakeAfterCommit();
                outbox.wakeAfterCommit();
            });
            assertEquals(1, scan.getThreadPoolExecutor().getQueue().size());
        } finally {
            resume.countDown();
            scan.shutdown();
        }
        assertEquals(2, calls.get());
        verify(workers).execute(any(Runnable.class));
    }

    @Test
    void rejectedDispatchReleasesSlotAndWorkerSaturationDoesNotClaimIt() {
        var outbox = configured();
        when(workers.getActiveCount()).thenReturn(6, 0);
        outbox.requestScan();
        verifyNoInteractions(dispatcher);
        doThrow(new RejectedExecutionException()).doNothing().when(dispatcher).execute(any(Runnable.class));
        outbox.requestScan();
        outbox.requestScan();
        verify(dispatcher, times(2)).execute(any(Runnable.class));
    }

    @Test
    void pollingWithoutWakeupsStillScansInline() {
        var outbox = configured();
        ReflectionTestUtils.setField(outbox, "commitWakeup", false);
        var probe = new AtomicInteger();
        ReflectionTestUtils.setField(outbox, "jdbc", new JdbcTemplate(db) {
            @Override
            public <T> List<T> query(String sql, RowMapper<T> mapper, Object... args) {
                probe.incrementAndGet();
                return List.of();
            }
        });
        outbox.wakeAfterCommit();
        assertEquals(0, probe.get());
        outbox.poll();
        assertEquals(1, probe.get());
        verifyNoInteractions(dispatcher);
        verify(workers, times(0)).execute(any(Runnable.class));
    }

    @Test
    void newConfirmationNeedsNoReadAndReplayKeepsOriginalTime() {
        var outbox = completionFixture();
        confirm(outbox, 1);
        assertEquals(0, statusReads());
        assertEquals("S", state(1));
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM ticket_outbox WHERE order_id=1"
                + " AND delivery_state='SENT' AND sent_at IS NOT NULL AND last_error IS NULL", Integer.class));
        // 模拟业务确认已提交、待办重新投递；原 S 时间不应随重放更新。
        jdbc.update("UPDATE confirm_order SET update_time='2000-01-01' WHERE id=1");
        jdbc.update("UPDATE ticket_outbox SET delivery_state='PENDING',sent_at=NULL WHERE order_id=1");
        confirm(outbox, 1);
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM confirm_order WHERE id=1"
                + " AND update_time='2000-01-01'", Integer.class));
        assertEquals("SENT", jdbc.queryForObject("SELECT delivery_state FROM ticket_outbox WHERE order_id=1", String.class));
    }

    @Test
    void invalidOrMissingOrderDoesNotAcknowledgeDelivery() {
        var outbox = completionFixture();
        for (var status : List.of("I", "P", "F", "E", "C", "w", "s")) {
            jdbc.update("UPDATE confirm_order SET status=? WHERE id=1", status);
            assertThrows(IllegalStateException.class, () -> confirm(outbox, 1));
            assertEquals(status, state(1));
        }
        assertThrows(EmptyResultDataAccessException.class, () -> confirm(outbox, 2));
        assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM ticket_outbox WHERE delivery_state='PENDING'", Integer.class));
    }

    @Test
    void failureToAcknowledgeRestoresWaitingOrder() {
        var outbox = completionFixture();
        jdbc.execute("ALTER TABLE ticket_outbox ADD CHECK(sent_at IS NULL)");
        assertThrows(DataIntegrityViolationException.class, () -> confirm(outbox, 1));
        assertEquals("W", state(1));
        assertEquals("retry", jdbc.queryForObject("SELECT last_error FROM ticket_outbox WHERE order_id=1", String.class));
    }

    private TicketOutboxService completionFixture() {
        // 模拟 MySQL 忽略字母大小写的排序规则，防止状态条件比原先的 Java 判断更宽松。
        jdbc.execute("CREATE TABLE confirm_order(id BIGINT PRIMARY KEY,status VARCHAR_IGNORECASE(1),update_time TIMESTAMP(3))");
        jdbc.execute("CREATE TABLE ticket_outbox(order_id BIGINT PRIMARY KEY,delivery_state VARCHAR,sent_at TIMESTAMP(3),last_error VARCHAR)");
        jdbc.update("INSERT INTO confirm_order VALUES (1,'W',NULL)");
        jdbc.update("INSERT INTO ticket_outbox VALUES (1,'PENDING',NULL,'retry'),(2,'PENDING',NULL,'retry')");
        return configured();
    }

    private void confirm(TicketOutboxService outbox, long id) {
        // 从已取得会员成功回执的确认事务开始，隔离网络与租约重试的影响。
        ReflectionTestUtils.invokeMethod(outbox, "completeIssued", id);
    }

    private int statusReads() {
        return jdbc.queryForObject("SELECT COALESCE(SUM(execution_count),0) FROM information_schema.query_statistics"
                + " WHERE LOWER(sql_statement) LIKE ?", Integer.class, "select%from confirm_order%");
    }

    private String state(long id) {
        return jdbc.queryForObject("SELECT status FROM confirm_order WHERE id=?", String.class, id);
    }

    private TicketOutboxService service() {
        TransactionSynchronizationManager.initSynchronization();
        return configured();
    }

    private TicketOutboxService configured() {
        when(workers.getMaxPoolSize()).thenReturn(6);
        var service = new TicketOutboxService(16);
        ReflectionTestUtils.setField(service, "ticketWorkers", workers);
        ReflectionTestUtils.setField(service, "ticketDispatcher", dispatcher);
        ReflectionTestUtils.setField(service, "jdbc", jdbc);
        ReflectionTestUtils.setField(service, "tx", tx);
        ReflectionTestUtils.setField(service, "commitWakeup", true);
        return service;
    }
}
