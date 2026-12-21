package com.wei.xin12306.member.service;

import jdk.jfr.Event;
import jdk.jfr.Name;
import jdk.jfr.StackTrace;
import jdk.jfr.Timespan;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.util.function.Supplier;

/** JFR records only stage timings and no ticket or passenger identifiers. */
@Name("xin.MemberTicketTiming")
@StackTrace(false)
public class TicketWriteTiming extends Event {
    String phase;
    int count;
    @Timespan(Timespan.NANOSECONDS)
    long nanos;

    static void trackCommit(int count) {
        var event = new TicketWriteTiming();
        if (!event.isEnabled()) { return; }
        // Measure Spring's commit phase independently of the SQL statements in the method.
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            private long started;

            @Override
            public void beforeCommit(boolean readOnly) {
                started = System.nanoTime();
            }

            @Override
            public void afterCommit() {
                event.phase = "member.ticket.multi.commit";
                event.count = count;
                event.nanos = System.nanoTime() - started;
                event.commit();
            }
        });
    }

    public static <T> T measure(String phase, Supplier<T> work) {
        return measure(phase, 1, work);
    }

    public static <T> T measure(String phase, int count, Supplier<T> work) {
        var event = new TicketWriteTiming();
        if (!event.isEnabled()) { return work.get(); }
        long started = System.nanoTime();
        try {
            return work.get();
        } finally {
            event.phase = phase;
            event.count = count;
            event.nanos = System.nanoTime() - started;
            event.commit();
        }
    }
}
