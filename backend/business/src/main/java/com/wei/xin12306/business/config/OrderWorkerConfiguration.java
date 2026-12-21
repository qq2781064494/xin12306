package com.wei.xin12306.business.config;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;

@Configuration(proxyBeanMethods = false)
public class OrderWorkerConfiguration {
    @Bean
    public ThreadPoolTaskExecutor seatWorkers() {
        return workers("order-seat-", 4);
    }

    @Bean
    public ThreadPoolTaskExecutor ticketWorkers() {
        return workers("order-ticket-", 6);
    }

    @Bean
    public ThreadPoolTaskExecutor ticketDispatcher() {
        ThreadPoolTaskExecutor executor = workers("order-ticket-dispatch-", 1);
        // A single scan can be queued when the previous task is returning.
        executor.setQueueCapacity(1);
        return executor;
    }

    private ThreadPoolTaskExecutor workers(String prefix, int size) {
        ThreadPoolTaskExecutor executor = new ThreadPoolTaskExecutor();
        executor.setThreadNamePrefix(prefix);
        executor.setCorePoolSize(size);
        executor.setMaxPoolSize(size);
        // The database retains work when every worker is busy, including across restarts.
        executor.setQueueCapacity(0);
        executor.setWaitForTasksToCompleteOnShutdown(true);
        executor.setAwaitTerminationSeconds(10);
        return executor;
    }
}
