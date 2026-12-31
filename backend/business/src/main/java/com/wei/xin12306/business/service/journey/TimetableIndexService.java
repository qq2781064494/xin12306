package com.wei.xin12306.business.service.journey;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.time.Duration;
import java.time.Instant;
import java.util.concurrent.atomic.AtomicLong;

import static com.wei.xin12306.business.service.journey.JourneyModel.*;

/** 单次发布完整不可变快照，读请求无锁；后台加载失败时保留旧版本并检查新鲜度。 */
@Service
public class TimetableIndexService {
    private static final Logger LOG = LoggerFactory.getLogger(TimetableIndexService.class);
    private final JourneyRepository repository;
    private final JourneyStandingInventoryService standing;
    private final AtomicLong version = new AtomicLong();
    private volatile Snapshot current;
    private Instant lastReconcile = Instant.EPOCH;

    public TimetableIndexService(JourneyRepository repository, JourneyStandingInventoryService standing) {
        this.repository = repository;
        this.standing = standing;
    }

    public Snapshot snapshot() {
        Snapshot snapshot = current;
        if (snapshot == null) {
            // 等待首次加载的请求复用已发布版本；加载失败仍可重试。显式售罄补搜不走此分支。
            synchronized (this) {
                snapshot = current == null ? refresh() : current;
            }
        }
        if (Duration.between(snapshot.updatedAt, Instant.now()).toSeconds() > 15) {
            throw new IllegalStateException("余票索引正在恢复，请稍后重试");
        }
        return snapshot;
    }

    public synchronized Snapshot refresh() {
        if (Duration.between(lastReconcile, Instant.now()).toSeconds() >= 60) {
            standing.ensureInventory();
            lastReconcile = Instant.now();
        }
        Snapshot replacement = repository.load(version.incrementAndGet());
        current = replacement;
        return replacement;
    }

    @Scheduled(fixedDelayString = "${railway.journey.refresh-millis:2000}", initialDelay = 3000)
    public void refreshInBackground() {
        try { refresh(); }
        catch (RuntimeException failure) { LOG.warn("中转索引刷新失败，保留上一完整版本", failure); }
    }
}
