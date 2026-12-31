package com.wei.xin12306.business.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.pagehelper.PageInterceptor;
import com.wei.xin12306.business.controller.SeatSellController;
import com.wei.xin12306.business.controller.admin.*;
import com.wei.xin12306.business.mapper.*;
import com.wei.xin12306.business.req.*;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;

import java.security.MessageDigest;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.Locale;
import java.util.function.Supplier;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

/** 显式执行，临时 H2 数据不含真实会员。比较控制器、分页、映射和完整响应序列化。 */
class DisplayReadBenchmark {
    @Test void read() throws Exception {
        var db = new SingleConnectionDataSource("jdbc:h2:mem:;MODE=MySQL", "sa", "", true);
        try {
            var jdbc = new JdbcTemplate(db);
            jdbc.execute("CREATE TABLE train AS SELECT X id, CONCAT('G',X) code, 'G' `type`, '甲' `start`,"
                    + "'jia' start_pinyin, TIME '08:00:00' start_time,'乙' `end`,'yi' end_pinyin, TIME '11:00:00' end_time,"
                    + "TIMESTAMP '2031-01-01 00:00:00' create_time, CAST(NULL AS TIMESTAMP) update_time FROM SYSTEM_RANGE(1,500)");
            jdbc.execute("CREATE TABLE confirm_order AS SELECT X id, X+10000000000000000 member_id, DATE '2031-01-01' `date`,"
                    + "'G1' train_code, '甲' `start`, '乙' `end`, 17 daily_train_ticket_id, 'I' `status`,"
                    + "TIMESTAMP '2031-01-01 00:00:00' create_time, CAST(NULL AS TIMESTAMP) update_time FROM SYSTEM_RANGE(1,500)");
            jdbc.execute("CREATE TABLE daily_train_seat AS SELECT X id, DATE '2031-01-01' `date`, 'G1' train_code,"
                    + "FLOOR((X-1)/100.0)+1 carriage_index, LPAD(MOD(X-1,100)+1,3,'0') `row`, 'A' col, '2' seat_type,"
                    + "MOD(X-1,100)+1 carriage_seat_index, '0011' sell, TIMESTAMP '2031-01-01 00:00:00' create_time,"
                    + "CAST(NULL AS TIMESTAMP) update_time FROM SYSTEM_RANGE(1,1200)");
            var factory = new SqlSessionFactoryBean();
            factory.setDataSource(db);
            factory.setMapperLocations(new ClassPathResource("mapper/DailyTrainSeatMapper.xml"),
                    new ClassPathResource("mapper/TrainMapper.xml"), new ClassPathResource("mapper/ConfirmOrderMapper.xml"));
            factory.setPlugins(new PageInterceptor());
            var session = new SqlSessionTemplate(factory.getObject());
            var trains = new TrainAdminController();
            var seats = new DailyTrainSeatAdminController();
            var orders = new ConfirmOrderAdminController();
            var sale = new SeatSellController();
            var train = new TrainService();
            var seat = new DailyTrainSeatService();
            var order = new ConfirmOrderService();
            setField(train, "trainMapper", session.getMapper(TrainMapper.class));
            setField(seat, "dailyTrainSeatMapper", session.getMapper(DailyTrainSeatMapper.class));
            setField(order, "confirmOrderMapper", session.getMapper(ConfirmOrderMapper.class));
            setField(trains, "trainService", train);
            setField(seats, "dailyTrainSeatService", seat);
            setField(orders, "confirmOrderService", order);
            setField(sale, "dailyTrainSeatService", seat);

            for (int size : new int[]{10, 100}) {
                var t = new TrainQueryReq();
                var s = new DailyTrainSeatQueryReq();
                var o = new ConfirmOrderQueryReq();
                for (var req : java.util.List.of(t, s, o)) {
                    req.setPage(2);
                    req.setSize(size);
                }
                measure("train-" + size, () -> trains.queryList(t), 500, size);
                measure("seat-" + size, () -> seats.queryList(s), 1200, size);
                measure("order-" + size, () -> orders.queryList(o), 500, size);
            }
            var request = new SeatSellReq();
            request.setDate(java.sql.Date.valueOf("2031-01-01"));
            request.setTrainCode("G1");
            measure("sale", () -> sale.query(request), 1200, 1200);
        } finally {
            db.destroy();
        }
    }

    // 用完整响应作跨版本对照，字节比较和摘要运算都在计时之外。
    private void measure(String name, Supplier<?> query, int total, int size) throws Exception {
        var json = new ObjectMapper();
        var expected = json.writeValueAsBytes(query.get());
        var content = json.readTree(expected).required("content");
        if (content.isObject()) {
            assertEquals(total, content.required("total").asInt());
            content = content.required("list");
        }
        assertEquals(size, content.size());
        long[] times = new long[201];
        for (int i = -300; i < times.length; i++) {
            long start = System.nanoTime();
            var result = json.writeValueAsBytes(query.get());
            if (i >= 0) times[i] = System.nanoTime() - start;
            assertArrayEquals(expected, result);
        }
        Arrays.sort(times);
        String digest = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(expected));
        System.out.printf(Locale.ROOT, "DISPLAY %s %.4f %.4f %s%n", name, times[100] / 1e6, times[190] / 1e6, digest);
    }
}
