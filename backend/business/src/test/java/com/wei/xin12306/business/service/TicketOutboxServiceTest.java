package com.wei.xin12306.business.service;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.transaction.support.TransactionSynchronizationUtils;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class TicketOutboxServiceTest {
    private final ThreadPoolTaskExecutor dispatcher = mock(ThreadPoolTaskExecutor.class);

    @AfterEach
    void clearSynchronization() {
        TransactionSynchronizationManager.clearSynchronization();
    }

    @Test
    void dispatchesOnlyAfterCommitAndCoalescesSignals() {
        var outbox = service();
        outbox.wakeAfterCommit();
        outbox.wakeAfterCommit();
        verifyNoInteractions(dispatcher);

        TransactionSynchronizationUtils.triggerAfterCommit();
        outbox.requestScan();
        verify(dispatcher).execute(any(Runnable.class));
    }

    @Test
    void rollbackDoesNotScheduleDispatch() {
        var outbox = service();
        outbox.wakeAfterCommit();
        TransactionSynchronizationUtils.triggerAfterCompletion(TransactionSynchronization.STATUS_ROLLED_BACK);
        verifyNoInteractions(dispatcher);
    }

    private TicketOutboxService service() {
        var workers = mock(ThreadPoolTaskExecutor.class);
        when(workers.getMaxPoolSize()).thenReturn(6);
        var service = new TicketOutboxService(16);
        ReflectionTestUtils.setField(service, "ticketWorkers", workers);
        ReflectionTestUtils.setField(service, "ticketDispatcher", dispatcher);
        ReflectionTestUtils.setField(service, "commitWakeup", true);
        TransactionSynchronizationManager.initSynchronization();
        return service;
    }
}
