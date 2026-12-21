package com.wei.xin12306.business.config;

import com.alibaba.csp.sentinel.slots.block.RuleConstant;
import com.alibaba.csp.sentinel.slots.block.flow.FlowRule;
import com.alibaba.csp.sentinel.slots.block.flow.FlowRuleManager;
import org.apache.ibatis.session.SqlSessionFactory;
import org.mybatis.spring.annotation.MapperScan;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.InitializingBean;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.cache.annotation.EnableCaching;
import org.springframework.cloud.openfeign.EnableFeignClients;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.ComponentScan;
import org.springframework.core.env.Environment;
import org.springframework.scheduling.annotation.EnableAsync;

import java.util.ArrayList;
import java.util.List;

@SpringBootApplication
@ComponentScan("com.wei")
// 扫描业务 Mapper 根包，MyBatis 会递归包含其下的 cust 子包。
@MapperScan("com.wei.xin12306.business.mapper")
@EnableFeignClients("com.wei.xin12306.business.feign")
@EnableCaching
@EnableAsync
@org.springframework.scheduling.annotation.EnableScheduling
public class BusinessApplication {

    private static final Logger LOG = LoggerFactory.getLogger(BusinessApplication.class);

    // 在启动阶段检查自定义 SQL，避免缺失映射直到异步出票时才暴露。
    @Bean
    public InitializingBean validateCustomMapperStatements(SqlSessionFactory sqlSessionFactory) {
        return () -> {
            String[] statementIds = {
                    "com.wei.xin12306.business.mapper.cust.DailyTrainTicketMapperCust.lockAffected",
                    "com.wei.xin12306.business.mapper.cust.DailyTrainTicketMapperCust.updateCountBySell",
                    "com.wei.xin12306.business.mapper.cust.SkTokenMapperCust.decrease",
                    "com.wei.xin12306.business.mapper.DailyTrainSeatMapper.updateSellIfMatches",
                    "com.wei.xin12306.business.mapper.DailyTrainSeatMapper.selectFullRouteAvailable",
                    "com.wei.xin12306.business.mapper.ConfirmOrderMapper.claimForProcessing",
                    "com.wei.xin12306.business.mapper.ConfirmOrderMapper.updateStatusFromPending",
                    "com.wei.xin12306.business.mapper.ConfirmOrderMapper.selectPendingWork"
            };
            for (String statementId : statementIds) {
                if (!sqlSessionFactory.getConfiguration().hasStatement(statementId)) {
                    throw new IllegalStateException("缺少 MyBatis 映射语句: " + statementId);
                }
            }
        };
    }

    public static void main(String[] args) {
        SpringApplication app = new SpringApplication(BusinessApplication.class);
        Environment env = app.run(args).getEnvironment();
        LOG.info("启动成功！！");
        LOG.info("测试地址: \thttp://127.0.0.1:{}{}/hello", env.getProperty("server.port"), env.getProperty("server.servlet.context-path"));

        // // 限流规则
        // initFlowRules();
        // LOG.info("已定义限流规则");
    }

    private static void initFlowRules(){
        List<FlowRule> rules = new ArrayList<>();
        FlowRule rule = new FlowRule();
        rule.setResource("doConfirm");
        rule.setGrade(RuleConstant.FLOW_GRADE_QPS);
        // Set limit QPS to 20.
        rule.setCount(1);
        rules.add(rule);
        FlowRuleManager.loadRules(rules);
    }
}
