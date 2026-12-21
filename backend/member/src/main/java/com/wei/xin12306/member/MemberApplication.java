package com.wei.xin12306.member;

import com.wei.xin12306.common.aspect.LogAspect;
import org.mybatis.spring.annotation.MapperScan;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.bridge.SLF4JBridgeHandler;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.ComponentScan;
import org.springframework.core.env.Environment;

import javax.sql.DataSource;
import java.sql.Connection;
import java.util.logging.LogManager;

/**
 * @author wjx
 * @ClassName MemberApplication
 * @description:
 * @date 2024-05-07 16:11
 * @version: 1.0
 */
@ComponentScan("com.wei")
@MapperScan("com.wei.xin12306.member.mapper")
@SpringBootApplication
public class MemberApplication {

    private static final Logger LOG = LoggerFactory.getLogger(MemberApplication.class);
    public static void main(String[] args) {
//        LogManager.getLogManager().reset();
//        SLF4JBridgeHandler.removeHandlersForRootLogger();  // 防止重复注册
//        SLF4JBridgeHandler.install();                      // 安装桥接器
        SpringApplication app = new SpringApplication(MemberApplication.class);
        Environment env = app.run(args).getEnvironment();
        LOG.info("启动成功！！");
        LOG.info("测试地址: \thttp://127.0.0.1:{}{}/test/hello", env.getProperty("server.port"), env.getProperty("server.servlet.context-path"));

    }
}
