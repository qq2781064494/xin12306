package com.wei.xin12306.batch.config;

import com.wei.xin12306.batch.job.KnowledgeRefreshJob;
import org.quartz.CronScheduleBuilder;
import org.quartz.JobBuilder;
import org.quartz.JobKey;
import org.quartz.Scheduler;
import org.quartz.TriggerBuilder;
import org.quartz.TriggerKey;
import org.springframework.boot.ApplicationRunner;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.beans.factory.annotation.Value;
import org.quartz.SimpleScheduleBuilder;

/** Reuse the existing Quartz scheduler; source-specific intervals are checked by the KB service. */
@Configuration
@ConditionalOnProperty(name = "xin.scheduler.mode", havingValue = "batch")
public class KnowledgeScheduleConfig {
    @Bean
    ApplicationRunner installKnowledgeRefresh(Scheduler scheduler,
            @Value("${xin.scheduler.interval-seconds:60}") int intervalSeconds) {
        if (intervalSeconds < 10 || intervalSeconds > 3600) throw new IllegalArgumentException("Invalid knowledge poll interval");
        return args -> {
            JobKey jobKey = new JobKey("KnowledgeRefreshJob", "KNOWLEDGE");
            TriggerKey triggerKey = new TriggerKey("KnowledgeRefreshTrigger", "KNOWLEDGE");
            var trigger = TriggerBuilder.newTrigger().withIdentity(triggerKey).forJob(jobKey)
                    .withSchedule(SimpleScheduleBuilder.simpleSchedule().withIntervalInSeconds(intervalSeconds)
                            .repeatForever().withMisfireHandlingInstructionNextWithRemainingCount()).build();
            if (scheduler.checkExists(jobKey)) {
                if (scheduler.getJobDetail(jobKey).getJobClass() != KnowledgeRefreshJob.class) {
                    throw new IllegalStateException("Knowledge job name is occupied by another class");
                }
                if (scheduler.checkExists(triggerKey)) scheduler.rescheduleJob(triggerKey, trigger);
                else scheduler.scheduleJob(trigger);
            } else {
                scheduler.scheduleJob(JobBuilder.newJob(KnowledgeRefreshJob.class).withIdentity(jobKey).build(), trigger);
            }
        };
    }
}
