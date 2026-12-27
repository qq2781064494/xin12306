package com.wei.xin12306.business.service;

import com.wei.xin12306.common.util.SnowUtil;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.scheduling.support.CronExpression;
import org.springframework.stereotype.Service;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.LocalDate;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import java.util.List;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicReference;

/** 预录入模板每天自动补齐售票窗口，执行记录、进度和失败原因可在管理端查看。 */
@Service
public class TimetableBatchService {
    private final JdbcTemplate jdbc;
    private final DailyTrainService trains;
    private final ThreadPoolTaskExecutor workers;
    private final boolean automaticEnabled;
    private final int horizonDays;
    private final CronExpression schedule;
    private static final DateTimeFormatter DISPLAY_TIME = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");

    public TimetableBatchService(JdbcTemplate jdbc, DailyTrainService trains,
                                @org.springframework.beans.factory.annotation.Qualifier("timetableWorkers")
                                ThreadPoolTaskExecutor timetableWorkers,
                                @Value("${railway.fixed-timetable.enabled:true}") boolean automaticEnabled,
                                @Value("${railway.fixed-timetable.horizon-days:15}") int horizonDays,
                                @Value("${railway.fixed-timetable.cron:0 10 0 * * *}") String cron) {
        if (horizonDays < 1 || horizonDays > 31) { throw new IllegalArgumentException("日批窗口必须在1至31天之间"); }
        this.jdbc = jdbc;
        this.trains = trains;
        this.workers = timetableWorkers;
        this.automaticEnabled = automaticEnabled;
        this.horizonDays = horizonDays;
        this.schedule = CronExpression.parse(cron);
    }

    public boolean isAutomaticEnabled() { return automaticEnabled; }
    public int horizonDays() { return horizonDays; }

    /** 共享已校验的日批配置；旅客侧无需读取管理任务历史和故障信息。 */
    public ZonedDateTime nextRunAfter(ZonedDateTime reference) {
        return automaticEnabled ? schedule.next(reference) : null;
    }

    public BatchStatus status() {
        List<BatchRun> history = jdbc.query("SELECT * FROM timetable_batch_run ORDER BY started_at DESC,id DESC LIMIT 10",
                (rs, index) -> run(rs));
        ZonedDateTime next = nextRunAfter(ZonedDateTime.now(TimetableTime.ZONE));
        Integer templates = jdbc.queryForObject("SELECT COUNT(*) FROM train", Integer.class);
        return new BatchStatus(automaticEnabled, horizonDays, next == null ? null : DISPLAY_TIME.format(next),
                templates == null ? 0 : templates, history.isEmpty() ? null : history.get(0), history);
    }

    public BatchStatus start(Trigger trigger) {
        // 崩溃遗留的执行记录只在租约过期后让出位置；唯一键让并发“补跑”复用正在执行的任务。
        expireAbandoned();
        long id = SnowUtil.getSnowflakeNextId();
        LocalDate today = LocalDate.now(TimetableTime.ZONE);
        try {
            jdbc.update("""
                    INSERT INTO timetable_batch_run
                        (id,trigger_type,target_date,horizon_days,status,active_slot,lease_until,started_at)
                    VALUES(?,?,?,?,'RUNNING',1,DATE_ADD(NOW(3),INTERVAL 10 MINUTE),NOW(3))
                    """, id, trigger.name(), java.sql.Date.valueOf(today), horizonDays);
        } catch (DataIntegrityViolationException existing) {
            if (existing.getMostSpecificCause() instanceof SQLException sql && sql.getErrorCode() == 1062) {
                return status();
            }
            throw existing;
        }
        try {
            workers.execute(() -> execute(id, today));
        } catch (RejectedExecutionException unavailable) {
            finish(id, "FAILED", new DailyTrainService.GenerationProgress(0, 0, 0, 0, 0, null, null),
                    "日批工作线程暂不可用，请重新补跑");
        }
        return status();
    }

    public void recoverExpired() {
        if (automaticEnabled && expireAbandoned() > 0) { start(Trigger.RECOVERY); }
    }

    private int expireAbandoned() {
        return jdbc.update("""
                UPDATE timetable_batch_run SET status='INTERRUPTED',active_slot=NULL,finished_at=NOW(3),
                    error_message='执行中断，租约已到期，将补齐未完成的运行实例'
                WHERE active_slot=1 AND lease_until<NOW(3)
                """);
    }

    private void execute(long id, LocalDate today) {
        var last = new AtomicReference<>(new DailyTrainService.GenerationProgress(0, 0, 0, 0, 0, null, null));
        try {
            var result = trains.generateWindow(today, horizonDays, progress -> {
                last.set(progress);
                // 有界刷新进度并续租，避免每个库存区间产生一条管理状态写入。
                if (progress.completed() % 10 == 0 || progress.completed() == progress.total()) {
                    int changed = jdbc.update("""
                            UPDATE timetable_batch_run SET total_runs=?,completed_runs=?,created_runs=?,
                                skipped_runs=?,failed_runs=?,last_train_code=?,error_message=?,
                                lease_until=DATE_ADD(NOW(3),INTERVAL 10 MINUTE)
                            WHERE id=? AND status='RUNNING' AND active_slot=1
                            """, progress.total(), progress.completed(), progress.created(), progress.skipped(),
                            progress.failed(), progress.lastTrainCode(), shortened(progress.errorMessage()), id);
                    if (changed != 1) { throw new IllegalStateException("日批执行租约已失效"); }
                }
            });
            finish(id, result.failed() == 0 ? "SUCCESS" : "PARTIAL", result, result.errorMessage());
        } catch (RuntimeException failure) {
            finish(id, "FAILED", last.get(), failure.getMessage());
        }
    }

    private void finish(long id, String status, DailyTrainService.GenerationProgress progress, String error) {
        jdbc.update("""
                UPDATE timetable_batch_run SET status=?,active_slot=NULL,finished_at=NOW(3),total_runs=?,
                    completed_runs=?,created_runs=?,skipped_runs=?,failed_runs=?,last_train_code=?,error_message=?
                WHERE id=? AND status='RUNNING'
                """, status, progress.total(), progress.completed(), progress.created(), progress.skipped(),
                progress.failed(), progress.lastTrainCode(), shortened(error), id);
    }

    private static String shortened(String error) {
        return error == null ? null : error.substring(0, Math.min(1000, error.length()));
    }

    private static BatchRun run(ResultSet rs) throws SQLException {
        return new BatchRun(Long.toString(rs.getLong("id")), rs.getString("trigger_type"), rs.getString("status"),
                rs.getInt("total_runs"), rs.getInt("completed_runs"), rs.getInt("created_runs"),
                rs.getInt("skipped_runs"), rs.getInt("failed_runs"), rs.getString("last_train_code"),
                rs.getString("started_at"), rs.getString("finished_at"), rs.getString("error_message"));
    }

    public enum Trigger { STARTUP, DAILY, MANUAL, RECOVERY }
    public record BatchRun(String id, String triggerType, String status, int totalRuns, int completedRuns,
                           int createdRuns, int skippedRuns, int failedRuns, String lastTrainCode,
                           String startedAt, String finishedAt, String errorMessage) { }
    public record BatchStatus(boolean automaticEnabled, int horizonDays, String nextRunAt, int templateCount,
                              BatchRun lastRun, List<BatchRun> history) { }
}
