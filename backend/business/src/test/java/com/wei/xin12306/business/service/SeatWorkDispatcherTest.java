package com.wei.xin12306.business.service;

import com.wei.xin12306.business.config.OrderWorkerConfiguration;
import com.wei.xin12306.business.dto.ConfirmOrderMQDto;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.RedisScript;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;

import java.sql.Date;
import java.util.ArrayDeque;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

class SeatWorkDispatcherTest {
    private final SeatWorkDispatcher dispatcher = new SeatWorkDispatcher();
    private final SeatWorkSignals signals = new SeatWorkSignals(16);

    @BeforeEach void setup() {
        setField(dispatcher, "signals", signals);
    }

    @Test void onlySignalsAfterLastQuerySurviveTheHandoff() {
        var key = SeatWorkSignals.key(train(1));
        assertEquals("CONFIRM_ORDER-2031-01-01-T1", key);
        assertTrue(signals.schedule(key));
        signals.beforeRead(key);
        assertFalse(signals.schedule(key));
        // 第二页包含第一页处理期间提交的订单，无须再排一轮。
        signals.beforeRead(key);
        assertFalse(signals.finish(key, true));
        assertTrue(signals.schedule(key));
        signals.beforeRead(key);
        assertFalse(signals.schedule(key));
        assertTrue(signals.finish(key, true));
        assertFalse(signals.schedule(key), "交接完成之前不能并发重入");
    }

    @Test void shortPageOnlyCoalescesWhenMoreWorkArrivedAndTimeRemains() {
        String key = SeatWorkSignals.key(train(1));
        long ms = TimeUnit.MILLISECONDS.toNanos(1);
        signals.schedule(key);
        signals.beforeRead(key);
        assertEquals(0, signals.delayNanos(key, 4, 6 * ms, 100 * ms));
        signals.schedule(key);
        // 已处理的 6 ms 必须扣除；没有足够时间开始下一页则直接交接。
        assertEquals(10 * ms, signals.delayNanos(key, 3, 6 * ms, 11 * ms));
        assertEquals(0, signals.delayNanos(key, 3, 6 * ms, 10 * ms));
        assertEquals(0, signals.delayNanos(key, 3, 16 * ms, 100 * ms));
        for (int size : List.of(1, 2, 16, 64)) {
            assertEquals(0, signals.delayNanos(key, size, ms, 100 * ms));
        }
        assertTrue(signals.finish(key, true), "评估合并不能吞掉原通知");
        signals.beforeRead(key);
        assertFalse(signals.finish(key, true));
    }

    @Test void disabledCoalescingStillHandsOffPendingWork() {
        var immediate = new SeatWorkSignals(0);
        String key = SeatWorkSignals.key(train(1));
        immediate.schedule(key);
        immediate.beforeRead(key);
        immediate.schedule(key);
        assertEquals(0, immediate.delayNanos(key, 3, 0, Long.MAX_VALUE));
        assertTrue(immediate.finish(key, true));
    }

    private static ConfirmOrderMQDto train(int day) {
        var command = new ConfirmOrderMQDto();
        command.setDate(Date.valueOf("2031-01-0" + day));
        command.setTrainCode("T1");
        command.setLogId("turn-" + day);
        return command;
    }

    @Test void commitAfterEmptyReadSchedulesOneNewTurnAfterUnlock() throws Exception {
        // 真实的四线程、零队列执行器与 doConfirm；在 Redis 解锁前暂停，精确重现最后一次查询之后的提交。
        var workers = new OrderWorkerConfiguration().seatWorkers();
        // 两轮均完成后再关池，避免首轮刚投递就中断第二轮。
        var done = new CountDownLatch(2);
        var unlocking = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var submitted = new AtomicInteger();
        workers.setTaskDecorator(task -> {
            submitted.incrementAndGet();
            return () -> { try { task.run(); } finally { done.countDown(); } };
        });
        var orders = new ConfirmOrderService();
        setField(orders, "signals", signals);
        var mapper = mock(ConfirmOrderMapper.class);
        var redis = mock(StringRedisTemplate.class, RETURNS_DEEP_STUBS);
        when(redis.opsForValue().setIfAbsent(anyString(), anyString(), eq(60L), eq(TimeUnit.SECONDS))).thenReturn(true);
        when(redis.execute(any(RedisScript.class), anyList(), any())).thenAnswer(call -> {
            unlocking.countDown();
            if (!release.await(5, TimeUnit.SECONDS)) throw new AssertionError("未释放车次锁");
            return 1L;
        });
        var command = train(1);
        when(mapper.selectPendingWork(command.getDate(), "T1")).thenReturn(List.of());
        setField(orders, "redisTemplate", redis);
        setField(orders, "confirmOrderMapper", mapper);
        setField(dispatcher, "orders", orders);
        setField(dispatcher, "seatWorkers", workers);
        workers.initialize();
        try {
            dispatcher.wake(command);
            assertTrue(unlocking.await(5, TimeUnit.SECONDS));
            for (int i = 0; i < 100; i++) dispatcher.wake(train(1));
            assertEquals(1, submitted.get(), "原任务释放前不可并发处理同一车次");
            release.countDown();
            assertTrue(done.await(5, TimeUnit.SECONDS));
            assertEquals(2, submitted.get(), "空读之后的通知应合为一个独立轮次");
        } finally {
            release.countDown();
            workers.shutdown();
        }
        verify(mapper, times(2)).selectPendingWork(command.getDate(), "T1");
    }

    @Test void queuedSignalsCoalesceByTrainAndRunDate() {
        var tasks = new ArrayDeque<Runnable>();
        var workers = mock(ThreadPoolTaskExecutor.class);
        var orders = mock(ConfirmOrderService.class);
        setField(dispatcher, "seatWorkers", workers);
        setField(dispatcher, "orders", orders);
        doAnswer(call -> tasks.add(call.getArgument(0))).when(workers).execute(any(Runnable.class));
        // 模拟实际 doConfirm 在 SELECT 前消化排队期间已到达的通知。
        doAnswer(call -> {
            signals.beforeRead(SeatWorkSignals.key(call.getArgument(0)));
            return null;
        }).when(orders).doConfirm(any());
        dispatcher.wake(train(1));
        dispatcher.wake(train(1));
        dispatcher.wake(train(2));
        assertEquals(2, tasks.size());
        tasks.remove().run();
        tasks.remove().run();
        assertTrue(tasks.isEmpty(), "启动前的通知不应产生空转");
        verify(orders, times(2)).doConfirm(any());
    }

    @Test void rejectedFollowUpAndFailedTurnBothReleaseTheTrainForRecovery() {
        var tasks = new ArrayDeque<Runnable>();
        var workers = mock(ThreadPoolTaskExecutor.class);
        var orders = mock(ConfirmOrderService.class);
        setField(dispatcher, "seatWorkers", workers);
        setField(dispatcher, "orders", orders);
        doAnswer(call -> tasks.add(call.getArgument(0)))
                .doThrow(new RejectedExecutionException())
                .doAnswer(call -> tasks.add(call.getArgument(0))).when(workers).execute(any(Runnable.class));
        doAnswer(call -> { dispatcher.wake(train(1)); return null; })
                .doAnswer(call -> { dispatcher.wake(train(1)); throw new IllegalStateException("车次锁竞争"); })
                .doNothing().when(orders).doConfirm(any());

        // 首次追扫被拒；恢复扫描再次唤醒时抢锁失败，不能在原线程内重试或残留车次标记。
        for (int attempt = 0; attempt < 3; attempt++) {
            dispatcher.wake(train(1));
            assertEquals(1, tasks.size());
            tasks.remove().run();
            assertTrue(tasks.isEmpty());
        }
        verify(orders, times(3)).doConfirm(any());
        verify(workers, times(4)).execute(any(Runnable.class));
    }
}
