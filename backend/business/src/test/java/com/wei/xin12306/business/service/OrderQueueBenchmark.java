package com.wei.xin12306.business.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.pagehelper.PageInterceptor;
import com.wei.xin12306.business.controller.ConfirmOrderController;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.MemberLoginResp;
import com.zaxxer.hikari.HikariDataSource;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Locale;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

/** 只显式运行。两版均经过控制器、隔离 MySQL 和 JSON，不计登录与网络网关。 */
class OrderQueueBenchmark {
    @Test
    void pollSyntheticOrders() throws Exception {
        try (var ds = new HikariDataSource()) {
            int port = Integer.parseInt(System.getenv("BENCH_MYSQL_PORT"));
            ds.setJdbcUrl("jdbc:mysql://127.0.0.1:" + port + "/bench?useSSL=false&serverTimezone=Asia/Shanghai");
            ds.setReadOnly(true);
            ds.setUsername("bench");
            ds.setPassword(Files.readString(Path.of(System.getenv("BENCH_PASSWORD_FILE"))).strip());
            var factory = new SqlSessionFactoryBean();
            factory.setDataSource(ds);
            factory.setMapperLocations(new ClassPathResource("mapper/ConfirmOrderMapper.xml"));
            factory.setPlugins(new PageInterceptor());
            var session = new SqlSessionTemplate(factory.getObject());
            var service = new ConfirmOrderService();
            setField(service, "confirmOrderMapper", session.getMapper(ConfirmOrderMapper.class));
            setField(service, "jdbc", new JdbcTemplate(ds));
            var web = new ConfirmOrderController();
            setField(web, "confirmOrderService", service);
            var member = new MemberLoginResp();
            member.setId(1L);
            LoginMemberContext.setMember(member);
            var json = new ObjectMapper();
            // 顺序为已完成、处理中、短队、长历史短队、仅本人，以及万人队的前中后。
            long[][] cases = {{8000,-1}, {10001,0}, {40050,19}, {40000,19}, {100000,0},
                    {10002,1}, {15000,4999}, {20000,9999}};
            for (int i = 0; i < 100; i++) json.writeValueAsBytes(web.queryLineCount(cases[i % 5][0]));
            for (var sample : cases) {
                long[] ns = new long[51];
                for (int i = -5; i < ns.length; i++) {
                    long start = System.nanoTime();
                    byte[] response = json.writeValueAsBytes(web.queryLineCount(sample[0]));
                    if (i >= 0) ns[i] = System.nanoTime() - start;
                    var result = json.readTree(response);
                    assertTrue(result.path("success").asBoolean());
                    assertEquals(sample[1], result.required("content").longValue());
                }
                Arrays.sort(ns);
                System.out.printf(Locale.ROOT, "QUEUE %d %.3f %.3f ms%n", sample[0], ns[25]/1e6, ns[48]/1e6);
            }
        } finally {
            LoginMemberContext.remove();
        }
    }
}
