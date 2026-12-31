package com.wei.xin12306.business.service.journey;

import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.List;
import java.util.concurrent.*;

import static com.wei.xin12306.business.service.journey.JourneyModel.Snapshot;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 首次加载等待者可复用，但不能把失败、陈旧数据或后续主动刷新吞掉。 */
class TimetableIndexServiceTest {
    @Test
    void coldReadersShareOneLoadAndAnExplicitRefreshStillReplacesIt() throws Exception {
        var repository = mock(JourneyRepository.class);
        var index = new TimetableIndexService(repository, mock(JourneyStandingInventoryService.class));
        var ready = new CountDownLatch(16);
        var pool = Executors.newFixedThreadPool(16);
        try {
            // 暂持刷新锁，令同一批请求在首次发布前就绪。
            List<Future<Snapshot>> calls;
            when(repository.load(anyLong())).thenAnswer(i -> new Snapshot(i.getArgument(0), Instant.now(), List.of()));
            synchronized (index) {
                calls = java.util.stream.IntStream.range(0, 16).mapToObj(i -> pool.submit(() -> {
                    ready.countDown();
                    return index.snapshot();
                })).toList();
                assertTrue(ready.await(5, TimeUnit.SECONDS));
                verifyNoInteractions(repository);
            }
            Snapshot first = calls.get(0).get(5, TimeUnit.SECONDS);
            for (var call : calls) assertSame(first, call.get(5, TimeUnit.SECONDS));
            verify(repository, times(1)).load(anyLong());
            assertNotSame(first, index.refresh());
            verify(repository, times(2)).load(anyLong());
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    void failedFirstLoadCanRetryButAStaleSnapshotStillFailsClosed() {
        var repository = mock(JourneyRepository.class);
        var index = new TimetableIndexService(repository, mock(JourneyStandingInventoryService.class));
        var fresh = new Snapshot(3, Instant.now(), List.of());
        when(repository.load(anyLong())).thenThrow(new IllegalStateException("unavailable"))
                .thenReturn(new Snapshot(2, Instant.EPOCH, List.of())).thenReturn(fresh);
        assertThrows(IllegalStateException.class, index::snapshot);
        assertThrows(IllegalStateException.class, index::snapshot);
        index.refresh();
        assertSame(fresh, index.snapshot());
    }
}
