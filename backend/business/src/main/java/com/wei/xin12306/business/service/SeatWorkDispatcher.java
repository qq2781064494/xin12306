package com.wei.xin12306.business.service;

import cn.hutool.core.date.DateUtil;
import com.wei.xin12306.business.dto.ConfirmOrderMQDto;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Service;

import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.RejectedExecutionException;

@Service
public class SeatWorkDispatcher {
    private static final Logger LOG = LoggerFactory.getLogger(SeatWorkDispatcher.class);
    private final Set<String> running = ConcurrentHashMap.newKeySet();
    @Resource private ThreadPoolTaskExecutor seatWorkers;
    @Resource private ConfirmOrderService orders;

    public void wake(ConfirmOrderMQDto command) {
        String key = DateUtil.formatDate(command.getDate()) + ":" + command.getTrainCode();
        if (!running.add(key)) { return; }
        try {
            seatWorkers.execute(() -> {
                try {
                    orders.doConfirm(command);
                } catch (RuntimeException error) {
                    LOG.debug("Train work will be rechecked by the durable scan for {}", key, error);
                } finally {
                    running.remove(key);
                }
            });
        } catch (RejectedExecutionException full) {
            running.remove(key);
        }
        // Dropping a wakeup is safe. INIT orders remain in MySQL and the periodic scan rediscovers them.
    }
}
