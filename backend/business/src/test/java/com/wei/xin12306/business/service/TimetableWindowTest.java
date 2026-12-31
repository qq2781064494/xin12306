package com.wei.xin12306.business.service;

import com.wei.xin12306.business.domain.Train;
import org.h2.jdbcx.JdbcConnectionPool;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.LocalDate;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 真实事务和运行唯一键，缺模板时用空经停表触发原有逐趟失败分支。 */
class TimetableWindowTest {
    private final JdbcConnectionPool source = JdbcConnectionPool.create("jdbc:h2:mem:" + UUID.randomUUID()
            + ";MODE=MySQL;TIME ZONE=Asia/Shanghai;LOCK_TIMEOUT=5000", "sa", "");
    private final JdbcTemplate jdbc = new JdbcTemplate(source);
    private final DailyTrainService service = new DailyTrainService();
    private final TrainStationService stations = mock(TrainStationService.class);
    private final LocalDate today = LocalDate.of(2031, 1, 1);

    @BeforeEach void setup() {
        jdbc.execute("CREATE TABLE train(id BIGINT PRIMARY KEY, code VARCHAR(20) UNIQUE)");
        jdbc.execute("INSERT INTO train VALUES(1,'G1'),(2,'G2')");
        jdbc.execute("CREATE TABLE train_station(arrival_day_offset INT, departure_day_offset INT)");
        jdbc.execute("CREATE TABLE daily_train(`date` DATE,code VARCHAR(20),UNIQUE(`date`,code))");
        jdbc.execute("INSERT INTO daily_train VALUES('2031-01-01','G1'),('2031-01-01','G2')");
        var templates = mock(TrainService.class);
        when(templates.selectAll()).thenReturn(jdbc.query("SELECT id,code FROM train ORDER BY code", (rs, n) -> {
            var train = new Train();
            train.setId(rs.getLong(1));
            train.setCode(rs.getString(2));
            return train;
        }));
        ReflectionTestUtils.setField(service, "trainService", templates);
        ReflectionTestUtils.setField(service, "trainStationService", stations);
        ReflectionTestUtils.setField(service, "jdbc", jdbc);
        ReflectionTestUtils.setField(service, "transactionTemplate",
                new TransactionTemplate(new DataSourceTransactionManager(source)));
    }

    @AfterEach void close() { source.dispose(); }

    @Test void readEachDayAfreshAndReportEveryRunOutsideTheTransaction() {
        jdbc.execute("INSERT INTO train_station VALUES(0,1)");
        jdbc.execute("INSERT INTO daily_train VALUES('2030-12-31','G1'),('2030-12-31','G2')");
        var updates = new ArrayList<DailyTrainService.GenerationProgress>();
        var result = service.generateWindow(today, 1, progress -> {
            assertFalse(TransactionSynchronizationManager.isActualTransactionActive());
            updates.add(progress);
            if (progress.completed() == 2) {
                // 管理员在前一日完成后换掉次日车次。总数仍相同，不能漏掉 G2。
                jdbc.update("UPDATE daily_train SET code='EXTRA' WHERE `date`='2031-01-01' AND code='G2'");
            }
        });
        assertEquals(5, updates.size());
        assertEquals(List.of(1, 2, 3, 4), updates.stream().skip(1).map(p -> p.completed()).toList());
        assertEquals(3, result.skipped());
        assertEquals(1, result.failed());
        assertTrue(result.errorMessage().contains("G2 / 2031-01-01"));
        verify(stations).selectByTrainCode("G2");
    }

    @Test void waitsForConcurrentDeletionThenRechecksBeforeGenerating() throws Exception {
        var worker = Executors.newSingleThreadExecutor();
        try (var admin = source.getConnection(); var sql = admin.createStatement()) {
            admin.setAutoCommit(false);
            sql.executeUpdate("DELETE FROM daily_train WHERE code='G2'");
            var result = worker.submit(() -> service.generateWindow(today, 1, p -> {}));
            awaitLock(result);
            admin.commit();
            var progress = result.get(5, TimeUnit.SECONDS);
            assertEquals(1, progress.skipped());
            assertEquals(1, progress.failed());
            verify(stations).selectByTrainCode("G2");
        } finally {
            worker.shutdownNow();
        }
    }

    @Test void aCompetingGeneratorCanFillTheGapBeforeTheTemplateLockIsGranted() throws Exception {
        jdbc.update("DELETE FROM daily_train WHERE code='G2'");
        var worker = Executors.newSingleThreadExecutor();
        try (var other = source.getConnection(); var sql = other.createStatement()) {
            other.setAutoCommit(false);
            sql.executeQuery("SELECT id FROM train WHERE id=2 FOR UPDATE").close();
            var result = worker.submit(() -> service.generateWindow(today, 1, p -> {}));
            awaitLock(result);
            // 另一任务先完成。当前任务取得锁后必须重新查到实例，不能重置库存。
            sql.executeUpdate("INSERT INTO daily_train VALUES('2031-01-01','G2')");
            other.commit();
            assertEquals(2, result.get(5, TimeUnit.SECONDS).skipped());
            verifyNoInteractions(stations);
        } finally {
            worker.shutdownNow();
        }
    }

    private void awaitLock(Future<?> result) throws InterruptedException {
        // 观察实际的 H2 锁等待，避免用固定延时猜测任务进度。
        long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        while (!jdbc.queryForObject("SELECT EXISTS(SELECT 1 FROM INFORMATION_SCHEMA.SESSIONS WHERE BLOCKER_ID IS NOT NULL)",
                Boolean.class)) {
            assertFalse(result.isDone() || System.nanoTime() > end, "日批没有等待其他事务的行锁");
            Thread.sleep(10);
        }
    }
}
