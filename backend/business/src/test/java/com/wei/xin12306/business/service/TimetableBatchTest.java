package com.wei.xin12306.business.service;

import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import java.sql.SQLException;
import java.util.function.Consumer;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** 日批异步受理、互斥补跑与持久化完成状态的回归，不连接外部服务。 */
class TimetableBatchTest {
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final DailyTrainService trains = mock(DailyTrainService.class);
    private final ThreadPoolTaskExecutor workers = mock(ThreadPoolTaskExecutor.class);

    private TimetableBatchService service() {
        when(jdbc.update(contains("lease_until=DATE_ADD"), anyInt(), anyInt(), anyInt(), anyInt(), anyInt(),
                nullable(String.class), nullable(String.class), anyLong())).thenReturn(1);
        return new TimetableBatchService(jdbc, trains, workers, true, 15, "0 10 0 * * *");
    }

    @Test
    void manualRunReturnsBeforeGenerationAndPersistsItsFinalCounters() {
        var service = service();
        when(trains.generateWindow(any(), eq(15), any())).thenAnswer(call -> {
            Consumer<DailyTrainService.GenerationProgress> progress = call.getArgument(2);
            var result = new DailyTrainService.GenerationProgress(20, 20, 5, 15, 0, "G2", null);
            progress.accept(result);
            return result;
        });
        var status = service.start(TimetableBatchService.Trigger.MANUAL);
        assertTrue(status.automaticEnabled());
        assertNotNull(status.nextRunAt());
        verifyNoInteractions(trains);
        var task = ArgumentCaptor.forClass(Runnable.class);
        verify(workers).execute(task.capture());
        task.getValue().run();
        verify(jdbc).update(contains("SET status=?"), eq("SUCCESS"), eq(20), eq(20), eq(5), eq(15),
                eq(0), eq("G2"), isNull(), anyLong());
    }

    @Test
    void concurrentRequestReusesTheActiveBatchInsteadOfStartingAnotherWorker() {
        var service = service();
        when(jdbc.update(contains("INSERT INTO timetable_batch_run"), anyLong(), anyString(),
                any(java.sql.Date.class), eq(15))).thenThrow(
                new DuplicateKeyException("running slot occupied", new SQLException("duplicate", "23000", 1062)));
        service.start(TimetableBatchService.Trigger.MANUAL);
        verify(workers, never()).execute(any(Runnable.class));
    }

    @Test
    void failuresReleaseTheActiveSlotAndRemainVisibleForReruns() {
        var service = service();
        when(trains.generateWindow(any(), eq(15), any())).thenThrow(new IllegalStateException("database unavailable"));
        service.start(TimetableBatchService.Trigger.DAILY);
        var task = ArgumentCaptor.forClass(Runnable.class);
        verify(workers).execute(task.capture());
        task.getValue().run();
        verify(jdbc).update(contains("SET status=?"), eq("FAILED"), eq(0), eq(0), eq(0), eq(0),
                eq(0), isNull(), eq("database unavailable"), anyLong());
    }

    @Test
    void startupAndDailySchedulesBothUseTheSameReusableBatchService() {
        var batch = mock(TimetableBatchService.class);
        when(batch.isAutomaticEnabled()).thenReturn(true);
        var job = new FixedTimetableJob(batch);
        job.onStartup();
        job.fillWindow();
        verify(batch).start(TimetableBatchService.Trigger.STARTUP);
        verify(batch).start(TimetableBatchService.Trigger.DAILY);
    }
}
