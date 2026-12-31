package com.wei.xin12306.business.service;

import com.wei.xin12306.business.dto.ConfirmOrderMQDto;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Service;

import java.util.concurrent.RejectedExecutionException;

@Service
public class SeatWorkDispatcher {
    private static final Logger LOG = LoggerFactory.getLogger(SeatWorkDispatcher.class);
    @Resource private SeatWorkSignals signals;
    @Resource private ThreadPoolTaskExecutor seatWorkers;
    @Resource private ConfirmOrderService orders;

    public void wake(ConfirmOrderMQDto command) {
        var key = SeatWorkSignals.key(command);
        if (signals.schedule(key)) { submit(key, command); }
    }

    private void submit(String key, ConfirmOrderMQDto command) {
        try {
            seatWorkers.execute(() -> {
                boolean completed = false;
                try {
                    orders.doConfirm(command);
                    completed = true;
                } catch (RuntimeException error) {
                    LOG.debug("Train work will be rechecked by the durable scan for {}", key, error);
                } finally {
                    // 无后继时原子退场，否则保留本键，另投一轮，仍受线程池、限流和单轮预算约束。
                    if (signals.finish(key, completed)) { submit(key, command); }
                }
            });
        } catch (RejectedExecutionException full) {
            // 零队列已满时交还持久扫描；不占用提交线程，也不阻塞等待空位。
            signals.finish(key, false);
        }
    }
}
