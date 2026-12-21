package com.wei.xin12306.business.config;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;

/** 日批使用自己的单线程队列，后台补库不占用下单和出票工作线程。 */
@Configuration(proxyBeanMethods = false)
public class TimetableBatchConfiguration {
    @Bean
    public ThreadPoolTaskExecutor timetableWorkers() {
        var executor = new ThreadPoolTaskExecutor();
        executor.setThreadNamePrefix("timetable-batch-");
        executor.setCorePoolSize(1);
        executor.setMaxPoolSize(1);
        executor.setQueueCapacity(1);
        executor.setWaitForTasksToCompleteOnShutdown(true);
        executor.setAwaitTerminationSeconds(10);
        return executor;
    }
}
