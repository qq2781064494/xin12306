package com.wei.xin12306.business.config;

import org.apache.rocketmq.client.producer.DefaultMQProducer;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.env.Environment;

/** RocketMQ 生产者配置，NameServer 地址由 application.properties 注入。 */
@Configuration
public class RocketMQConfig {
    @Bean
    public RocketMQTemplate rocketMQTemplate(Environment environment) {
        RocketMQTemplate template = new RocketMQTemplate();
        DefaultMQProducer producer = new DefaultMQProducer();
        producer.setProducerGroup(environment.getProperty(
                "rocketmq.producer.group", "xin12306-business-producer"));
        producer.setNamesrvAddr(environment.getProperty(
                "rocketmq.name-server", "127.0.0.1:9876"));
        producer.setSendMsgTimeout(3000);
        template.setProducer(producer);
        return template;
    }
}
