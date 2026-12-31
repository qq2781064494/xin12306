package com.wei.xin12306.business.service;

import cn.hutool.core.date.DateUtil;
import com.wei.xin12306.business.dto.ConfirmOrderMQDto;
import com.wei.xin12306.business.enums.RedisKeyPreEnum;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.LockSupport;

/** 仅合并本机通知；订单状态和跨实例互斥仍由数据库和 Redis 决定。 */
@Component
final class SeatWorkSignals {
    // 无键表示空闲，false 表示已调度，true 表示还有一次未被查询覆盖的通知。
    private final ConcurrentHashMap<String, Boolean> running = new ConcurrentHashMap<>();
    private final long gap;

    SeatWorkSignals(@Value("${orders.seat-coalesce-ms:0}") int millis) {
        if (millis < 0 || millis > 20) { throw new IllegalArgumentException("orders.seat-coalesce-ms 应在 0–20 之间"); }
        gap = TimeUnit.MILLISECONDS.toNanos(millis);
    }

    static String key(ConfirmOrderMQDto command) {
        return RedisKeyPreEnum.CONFIRM_ORDER + "-" + DateUtil.formatDate(command.getDate()) + "-" + command.getTrainCode();
    }

    boolean schedule(String key) {
        return !running.merge(key, false, (previous, ignored) -> true);
    }

    long beforeRead(String key) {
        // 通知只在事务提交后发出。先清再查，查询执行期间的新通知会保留到下一页或交接。
        running.replace(key, true, false);
        return System.nanoTime();
    }

    void afterPage(String key, int count, long started, long deadline) {
        // 占座事务已提交、连接已归还。只补足到下次读的间隔，不消费等待期间到达的通知。
        long now = System.nanoTime();
        long delay = delayNanos(key, count, now - started, deadline - now);
        if (delay > 0) { LockSupport.parkNanos(delay); }
    }

    long delayNanos(String key, int count, long elapsed, long remaining) {
        // 少量散单直接处理；有大批积压或者本轮预算不足时也不停顿。
        long delay = gap - elapsed;
        return count >= 3 && count < 16 && delay > 0 && delay < remaining && Boolean.TRUE.equals(running.get(key))
                ? delay : 0;
    }

    boolean finish(String key, boolean completed) {
        if (!completed) {
            running.remove(key);
            return false;
        }
        return !running.remove(key, false);
    }
}
