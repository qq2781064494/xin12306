package com.wei.xin12306.business.service;

import com.wei.xin12306.business.mapper.DailyTrainTicketMapper;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.*;

/** 显式执行的单笔事务基准；恢复测试数据在计时外，计入实际提交。 */
class SeatReservationTxnBenchmark {
    /** 从认领到提交的完整单笔路径。固定六站，只有 [2,5) 可以容纳最后几位乘客。 */
    @Test void automatic() throws Exception {
        for (int[] sample : List.of(new int[]{64, 0, 5}, new int[]{64, 59, 5}, new int[]{1200, 0, 5},
                new int[]{1200, 1195, 5}, new int[]{1200, 1195, 2}, new int[]{1200, 1195, 1})) {
            int total = sample[0], taken = sample[1], people = sample[2];
            var t = new SeatReservationTxnTest();
            try {
                t.prepare(6, 0);
                var factory = new SqlSessionFactoryBean();
                factory.setDataSource(t.jdbc.getDataSource());
                factory.setMapperLocations(new ClassPathResource("mapper/DailyTrainTicketMapper.xml"));
                var routes = new DailyTrainTicketService();
                setField(routes, "dailyTrainTicketMapper", new SqlSessionTemplate(factory.getObject()).getMapper(DailyTrainTicketMapper.class));
                var service = t.automaticService(t.seatMapper, routes, Collections.nCopies(people, "2").toArray(String[]::new));
                t.jdbc.execute("ALTER TABLE daily_train_ticket ADD (start_pinyin VARCHAR,end_pinyin VARCHAR,"
                        + "ydz_price DECIMAL,edz_price DECIMAL,yw_price DECIMAL,rw_price DECIMAL,yz_price DECIMAL,"
                        + "create_time TIMESTAMP,update_time TIMESTAMP)");
                t.jdbc.execute("UPDATE daily_train_ticket SET start='X' WHERE id<>2005");
                t.jdbc.execute("CREATE INDEX seat_route_type ON daily_train_seat(date,train_code,seat_type,carriage_index,carriage_seat_index)");
                // 车内每 60 个座位换一节车厢。主键倒序，因此每轮恢复的座位主键应由大至小。
                t.jdbc.update("INSERT INTO daily_train_seat SELECT ?-X,?,'T1','2',CASE WHEN X<=? THEN '011111' ELSE '010001' END,"
                        + "NULL,CAST(FLOOR((X-1)/60) AS INT)+1,MOD(X-1,60)+1,LPAD(CAST(MOD(X-1,60)+1 AS VARCHAR),2,'0'),'A'"
                        + " FROM SYSTEM_RANGE(1,?)", total + 1, t.order.getDate(), taken, total);
                long[] ns = new long[151];
                for (int i = -100; i < ns.length; i++) {
                    t.jdbc.update("UPDATE confirm_order SET status='I'");
                    t.jdbc.update("DELETE FROM ticket_outbox");
                    t.jdbc.update("UPDATE daily_train_ticket SET edz=5");
                    t.jdbc.update("UPDATE daily_train_seat SET sell='010001' WHERE id BETWEEN ? AND ?", total-taken-people+1, total-taken);
                    t.order.setStatus("I");
                    long start = System.nanoTime();
                    t.tx.executeWithoutResult(st -> invokeMethod(service, "sell", t.order));
                    if (i >= 0) ns[i] = System.nanoTime() - start;
                    assertEquals("W", t.jdbc.queryForObject("SELECT status FROM confirm_order", String.class));
                    assertEquals(5-people, t.jdbc.queryForObject("SELECT MIN(edz) FROM daily_train_ticket", Integer.class));
                    assertEquals(people, t.jdbc.queryForObject("SELECT COUNT(*) FROM daily_train_seat WHERE id BETWEEN ? AND ? AND sell='011111'",
                            Integer.class, total-taken-people+1, total-taken));
                }
                Arrays.sort(ns);
                System.out.printf(Locale.ROOT, "AUTO %d/%d passengers=%d p50=%.3f ms p95=%.3f ms%n", taken,total,people,ns[75]/1e6,ns[143]/1e6);
            } finally { t.close(); }
        }
    }

    @Test void measure() throws Exception {
        for (int n : List.of(8, 37)) for (int k : List.of(1, 5)) {
            var test = new SeatReservationTxnTest();
            try {
                test.prepare(n, k);
                long[] ns = new long[151];
                for (int i = -400; i < ns.length; i++) {
                    test.jdbc.update("UPDATE daily_train_ticket SET edz=5");
                    test.jdbc.update("UPDATE daily_train_seat SET sell=?", "0".repeat(n));
                    test.jdbc.update("UPDATE confirm_order SET status='P'");
                    test.jdbc.update("DELETE FROM ticket_outbox");
                    long started = System.nanoTime();
                    test.reserve();
                    if (i >= 0) ns[i] = System.nanoTime() - started;
                    assertEquals(5-k, test.jdbc.queryForObject("SELECT MIN(edz) FROM daily_train_ticket", Integer.class));
                    assertEquals(1, test.jdbc.queryForObject("SELECT COUNT(*) FROM ticket_outbox", Integer.class));
                }
                Arrays.sort(ns);
                System.out.printf(Locale.ROOT, "RESERVE %d %d p50=%.3f ms p95=%.3f ms%n", n, k, ns[75]/1e6, ns[143]/1e6);
            } finally { test.close(); }
        }
    }
}
