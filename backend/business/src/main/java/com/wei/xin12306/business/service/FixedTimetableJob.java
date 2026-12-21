package com.wei.xin12306.business.service;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** A frozen template repeats daily, without requiring a running Quartz service or external data feed. */
@Component
public class FixedTimetableJob {
    private static final Logger LOG = LoggerFactory.getLogger(FixedTimetableJob.class);
    private final TimetableBatchService batch;

    public FixedTimetableJob(TimetableBatchService batch) {
        this.batch = batch;
    }

    @EventListener(ApplicationReadyEvent.class)
    public void onStartup() {
        submit(TimetableBatchService.Trigger.STARTUP);
    }

    @Scheduled(cron = "${railway.fixed-timetable.cron:0 10 0 * * *}", zone = "Asia/Shanghai")
    public void fillWindow() {
        submit(TimetableBatchService.Trigger.DAILY);
    }

    @Scheduled(fixedDelay = 60000, initialDelay = 60000)
    public void recoverInterrupted() {
        try {
            batch.recoverExpired();
        } catch (RuntimeException failure) {
            LOG.error("日批中断恢复失败", failure);
        }
    }

    private void submit(TimetableBatchService.Trigger trigger) {
        if (!batch.isAutomaticEnabled()) { return; }
        try {
            batch.start(trigger);
        } catch (RuntimeException failure) {
            LOG.error("固定运行图日批启动失败，请检查增量迁移", failure);
        }
    }
}
