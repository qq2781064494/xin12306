package com.wei.xin12306.batch.job;

import org.quartz.JobBuilder;
import org.quartz.SimpleScheduleBuilder;
import org.quartz.TriggerBuilder;
import org.quartz.impl.StdSchedulerFactory;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Properties;
import java.util.Map;
import java.util.HashMap;
import com.alibaba.nacos.api.NacosFactory;
import org.yaml.snakeyaml.Yaml;
import org.yaml.snakeyaml.LoaderOptions;
import org.yaml.snakeyaml.constructor.SafeConstructor;
import org.springframework.util.PropertyPlaceholderHelper;

/** Run the same Quartz job independently when the ticketing batch/Nacos/MySQL stack is stopped. */
public final class KnowledgeSchedulerMain {
    private KnowledgeSchedulerMain() { }

    public static void main(String[] args) throws Exception {
        Properties bootstrap = new Properties();
        for (String[] pair : new String[][] {{"serverAddr", "NACOS_SERVER_ADDR"}, {"namespace", "NACOS_NAMESPACE"},
                {"username", "NACOS_USERNAME"}, {"password", "NACOS_PASSWORD"}}) {
            String value = System.getenv(pair[1]);
            if (value != null) bootstrap.setProperty(pair[0], value);
        }
        if (!bootstrap.containsKey("serverAddr") || !bootstrap.containsKey("namespace")) {
            throw new IllegalStateException("Nacos bootstrap settings are required");
        }
        var client = NacosFactory.createConfigService(bootstrap);
        Map<String, Object> settings = new HashMap<>();
        var yaml = new Yaml(new SafeConstructor(new LoaderOptions()));
        try {
            for (String[] document : new String[][] {{"SHARED", "infrastructure.yaml"}, {"BATCH", "runtime.yaml"}, {"BATCH", "credentials.yaml"}}) {
                String content = client.getConfig(document[1], document[0], 5000);
                if (content == null) throw new IllegalStateException("Required scheduler configuration is missing");
                Map<String, Object> mapping = yaml.load(content);
                settings.putAll(mapping);
            }
        } finally { client.shutDown(); }
        if (!"standalone".equals(settings.get("xin.scheduler.mode"))) {
            throw new IllegalStateException("Set xin.scheduler.mode=standalone before using the standalone scheduler");
        }
        var placeholders = new PropertyPlaceholderHelper("${", "}");
        String credential = String.valueOf(settings.getOrDefault("KB_SCHEDULER_CREDENTIAL_FILE", ""));
        String service = placeholders.replacePlaceholders(String.valueOf(settings.get("KB_SERVICE_URL")), key -> String.valueOf(settings.get(key)));
        int interval = ((Number) settings.getOrDefault("xin.scheduler.interval-seconds", 60)).intValue();
        if (interval < 10 || interval > 3600) throw new IllegalStateException("Invalid scheduler interval");
        KnowledgeRefreshJob.configureStandalone(service, credential);
        if (credential == null || !Files.isRegularFile(Path.of(credential))) {
            throw new IllegalStateException("Configure KB_SCHEDULER_CREDENTIAL_FILE before starting Quartz");
        }
        Properties properties = new Properties();
        properties.setProperty("org.quartz.scheduler.instanceName", "KnowledgeOnlyScheduler");
        properties.setProperty("org.quartz.threadPool.threadCount", "1");
        properties.setProperty("org.quartz.threadPool.class", "org.quartz.simpl.SimpleThreadPool");
        properties.setProperty("org.quartz.jobStore.class", "org.quartz.simpl.RAMJobStore");
        var scheduler = new StdSchedulerFactory(properties).getScheduler();
        var job = JobBuilder.newJob(KnowledgeRefreshJob.class).withIdentity("KnowledgeRefreshJob", "KNOWLEDGE").build();
        var trigger = TriggerBuilder.newTrigger().forJob(job).startNow()
                .withSchedule(SimpleScheduleBuilder.simpleSchedule().withIntervalInSeconds(interval).repeatForever()).build();
        scheduler.scheduleJob(job, trigger);
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            try { scheduler.shutdown(true); }
            catch (Exception ignored) { /* Process exit must not expose credential or HTTP details. */ }
        }));
        scheduler.start();
    }
}
