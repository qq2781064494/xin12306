package com.wei.xin12306.ticketingmcp;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.EnableConfigurationProperties;

/** 独立工具入口；不扫描 Business、Member、KB 或 Memo 的组件。 */
@SpringBootApplication
@EnableConfigurationProperties(TicketingMcpProperties.class)
public class TicketingMcpApplication {
    public static void main(String[] args) {
        SpringApplication.run(TicketingMcpApplication.class, args);
    }
}
