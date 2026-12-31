package com.wei.xin12306.business.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.pagehelper.PageInterceptor;
import com.wei.xin12306.business.controller.DailyTrainTicketController;
import com.wei.xin12306.business.controller.StationController;
import com.wei.xin12306.business.controller.admin.DailyTrainTicketAdminController;
import com.wei.xin12306.business.controller.admin.TrainAdminController;
import com.wei.xin12306.business.mapper.TrainMapper;
import com.wei.xin12306.business.mapper.DailyTrainTicketMapper;
import com.wei.xin12306.business.mapper.StationMapper;
import com.wei.xin12306.business.req.DailyTrainTicketQueryReq;
import com.zaxxer.hikari.HikariDataSource;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.*;
import java.util.function.Supplier;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

/** 显式运行。只读本机隔离的 bench 库，计入控制器、分页、真实 MySQL 往返和 JSON 序列化。 */
class TicketReadBenchmark {
    private final ObjectMapper json = new ObjectMapper();

    @Test
    void readFixedTimetable() throws Exception {
        try (var ds = new HikariDataSource()) {
            int port = Integer.parseInt(System.getenv("BENCH_MYSQL_PORT"));
            ds.setJdbcUrl("jdbc:mysql://127.0.0.1:" + port + "/bench?useSSL=false&serverTimezone=Asia/Shanghai");
            ds.setReadOnly(true);
            ds.setUsername("bench");
            ds.setPassword(Files.readString(Path.of(System.getenv("BENCH_PASSWORD_FILE"))).strip());
            var factory = new SqlSessionFactoryBean();
            factory.setDataSource(ds);
            factory.setMapperLocations(new ClassPathResource("mapper/DailyTrainTicketMapper.xml"),
                    new ClassPathResource("mapper/TrainMapper.xml"),
                    new ClassPathResource("mapper/StationMapper.xml"));
            factory.setPlugins(new PageInterceptor());
            var session = new SqlSessionTemplate(factory.getObject());
            var service = new DailyTrainTicketService();
            setField(service, "dailyTrainTicketMapper", session.getMapper(DailyTrainTicketMapper.class));
            var admin = new DailyTrainTicketAdminController();
            var web = new DailyTrainTicketController();
            setField(admin, "dailyTrainTicketService", service);
            setField(web, "dailyTrainTicketService", service);
            var stations = new StationService();
            var station = new StationController();
            setField(stations, "stationMapper", session.getMapper(StationMapper.class));
            setField(station, "stationService", stations);
            var jdbc = new JdbcTemplate(ds);
            assertEquals(440895, jdbc.queryForObject("SELECT COUNT(*) FROM daily_train_ticket", Integer.class));
            var date = jdbc.queryForObject("SELECT MIN(`date`) FROM daily_train_ticket", java.sql.Date.class);
            var req = new DailyTrainTicketQueryReq();
            req.setPage(1);
            req.setSize(10);
            // 与页面筛选条件一致，先用高频小结果集预热框架和连接池。
            req.setDate(date);
            req.setStart("北京南");
            req.setEnd("上海虹桥");
            for (int i = 0; i < 60; i++) json.writeValueAsBytes(web.queryList(req));
            measure("web-route", () -> web.queryList(req));
            req.setDate(null);
            measure("admin-route", () -> admin.queryList(req));
            req.setEnd(null);
            measure("admin-start", () -> admin.queryList(req));
            req.setStart(null);
            req.setEnd("上海虹桥");
            measure("admin-end", () -> admin.queryList(req));
            req.setEnd(null);
            req.setTrainCode("G1");
            measure("admin-train", () -> admin.queryList(req));
            req.setTrainCode(null);
            measure("admin-all", () -> admin.queryList(req));
            // 每个始发日 29,393 条，2940 页正好跨日；最后一页只有 5 条。
            for (int number : List.of(2, 2940, 22041, 44090, 44091)) {
                req.setPage(number);
                measure("admin-page-" + number, () -> admin.queryList(req));
            }
            req.setPage(1);
            req.setDate(date);
            measure("admin-date", () -> admin.queryList(req));
            measure("web-date", () -> web.queryList(req));
            measure("stations", station::queryList);
            var trains = new TrainService();
            var train = new TrainAdminController();
            setField(trains, "trainMapper", session.getMapper(TrainMapper.class));
            setField(train, "trainService", trains);
            measure("trains", train::queryList);
        }
    }

    private void measure(String name, Supplier<?> call) throws Exception {
        byte[] expected = json.writeValueAsBytes(call.get());
        assertTrue(json.readTree(expected).get("success").asBoolean());
        var digest = MessageDigest.getInstance("SHA-256").digest(expected);
        long[] times = new long[15];
        for (int i = -3; i < times.length; i++) {
            long start = System.nanoTime();
            byte[] response = json.writeValueAsBytes(call.get());
            if (i >= 0) times[i] = System.nanoTime() - start;
            assertArrayEquals(expected, response);
        }
        Arrays.sort(times);
        System.out.printf(Locale.ROOT, "READ %s %.3f ms %d bytes %s%n",
                name, times[7] / 1e6, expected.length, HexFormat.of().formatHex(digest));
    }
}
