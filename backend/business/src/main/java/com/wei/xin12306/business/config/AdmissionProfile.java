package com.wei.xin12306.business.config;

import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.metrics.IMetricsTracker;
import jdk.jfr.Event;
import jdk.jfr.Name;
import jdk.jfr.StackTrace;
import jdk.jfr.Timespan;
import org.springframework.beans.factory.config.BeanPostProcessor;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.util.function.Supplier;

/** Optional JFR timings contain only stage names, durations and runtime thread metadata. */
@Configuration(proxyBeanMethods = false)
@ConditionalOnProperty(name = "orders.profile-admission", havingValue = "true")
public class AdmissionProfile {
    private static volatile boolean enabled;

    @Bean
    public static BeanPostProcessor admissionPoolProbe() {
        enabled = true;
        return new BeanPostProcessor() {
            @Override
            public Object postProcessBeforeInitialization(Object bean, String name) {
                if (bean instanceof HikariDataSource pool) {
                    pool.setMetricsTrackerFactory((poolName, stats) -> new IMetricsTracker() {
                        @Override
                        public void recordConnectionAcquiredNanos(long nanos) {
                            record("pool.acquire", nanos);
                        }

                        @Override
                        public void recordConnectionUsageMillis(long millis) {
                            record("pool.hold", millis * 1_000_000);
                        }
                    });
                }
                return bean;
            }
        };
    }

    public static <T> T time(String phase, Supplier<T> work) {
        return time(phase, 1, work);
    }

    public static <T> T time(String phase, int count, Supplier<T> work) {
        if (!enabled) { return work.get(); }
        long started = System.nanoTime();
        try {
            return work.get();
        } finally {
            record(phase, System.nanoTime() - started, count);
        }
    }

    public static void time(String phase, Runnable work) {
        time(phase, () -> {
            work.run();
            return null;
        });
    }

    public static void trackCommit() {
        trackCommit("transaction.commit", 1);
    }

    public static void trackCommit(String phase, int count) {
        if (!enabled) { return; }
        // Start after the application SQL, and emit only for a successful transaction commit.
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            private long started;

            @Override
            public void beforeCompletion() {
                started = System.nanoTime();
            }

            @Override
            public void afterCommit() {
                record(phase, System.nanoTime() - started, count);
            }
        });
    }

    private static void record(String phase, long nanos) {
        record(phase, nanos, 1);
    }

    private static void record(String phase, long nanos, int count) {
        var event = new Timing();
        event.phase = phase;
        event.nanos = nanos;
        event.count = count;
        event.commit();
    }

    @Name("xin.AdmissionTiming")
    @StackTrace(false)
    static final class Timing extends Event {
        String phase;
        int count;
        @Timespan(Timespan.NANOSECONDS)
        long nanos;
    }
}
