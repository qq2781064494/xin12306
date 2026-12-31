package com.wei.xin12306.business.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.pagehelper.PageInterceptor;
import com.wei.xin12306.business.controller.admin.SkTokenAdminController;
import com.wei.xin12306.business.mapper.SkTokenMapper;
import com.wei.xin12306.business.mapper.cust.SkTokenMapperCust;
import com.wei.xin12306.business.req.SkTokenQueryReq;
import com.zaxxer.hikari.HikariDataSource;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.Locale;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

/** 显式运行，只读本机隔离库。对照两个版本时均计入控制器、分页、MySQL 和 JSON 序列化。 */
class TokenPageBenchmark {
    @Test void tokenPages() throws Exception {
        try (var ds = new HikariDataSource()) {
            int port = Integer.parseInt(System.getenv("BENCH_MYSQL_PORT"));
            ds.setJdbcUrl("jdbc:mysql://127.0.0.1:" + port + "/bench?useSSL=false&serverTimezone=Asia/Shanghai");
            ds.setReadOnly(true);
            ds.setUsername("bench");
            ds.setPassword(Files.readString(Path.of(System.getenv("BENCH_PASSWORD_FILE"))).strip());
            var jdbc = new JdbcTemplate(ds);
            assertEquals(8000, jdbc.queryForObject("SELECT COUNT(*) FROM sk_token", Integer.class));
            assertEquals(240960, jdbc.queryForObject("SELECT COUNT(*) FROM sk_token_shard", Integer.class));
            var factory = new SqlSessionFactoryBean();
            factory.setDataSource(ds);
            factory.setMapperLocations(new ClassPathResource("mapper/SkTokenMapper.xml"),
                    new ClassPathResource("mapper/cust/SkTokenMapperCust.xml"));
            factory.setPlugins(new PageInterceptor());
            var session = new SqlSessionTemplate(factory.getObject());
            var service = new SkTokenService();
            setField(service, "jdbc", jdbc);
            setField(service, "skTokenMapper", session.getMapper(SkTokenMapper.class));
            setField(service, "skTokenMapperCust", session.getMapper(SkTokenMapperCust.class));
            var api = new SkTokenAdminController();
            setField(api, "skTokenService", service);
            var json = new ObjectMapper();
            var req = new SkTokenQueryReq();
            for (int[] input : new int[][]{{1,10},{1,100},{80,100},{81,100}}) {
                req.setPage(input[0]);
                req.setSize(input[1]);
                var response = api.queryList(req);
                assertEquals(8000L, response.getContent().getTotal());
                assertEquals(input[0] > 80 ? 0 : input[1], response.getContent().getList().size());
                byte[] expected = json.writeValueAsBytes(response);
                long[] ns = new long[51];
                for (int i = -40; i < ns.length; i++) {
                    long start = System.nanoTime();
                    byte[] actual = json.writeValueAsBytes(api.queryList(req));
                    if (i >= 0) ns[i] = System.nanoTime() - start;
                    assertArrayEquals(expected, actual);
                }
                Arrays.sort(ns);
                var hash = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(expected));
                System.out.printf(Locale.ROOT, "TOKENS %d %d %.3f %.3f %s%n",
                        input[0], input[1], ns[25]/1e6, ns[48]/1e6, hash);
            }
        }
    }
}
