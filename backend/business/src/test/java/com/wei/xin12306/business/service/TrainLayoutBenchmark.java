package com.wei.xin12306.business.service;

import org.junit.jupiter.api.Test;
import java.util.Arrays;
import java.util.Locale;
import static org.junit.jupiter.api.Assertions.assertEquals;

/** 显式执行 -Dtest=TrainLayoutBenchmark，在独立 H2 内测量两条路径的真实事务。 */
class TrainLayoutBenchmark {
    @Test void generateLayouts() throws Exception {
        var test = new TrainLayoutGenerationTest();
        try {
            test.setup();
            for (int size : new int[]{56, 1000}) {
                test.jdbc.update("DELETE FROM train_carriage");
                test.jdbc.update("INSERT INTO train_carriage(id,train_code,`index`,seat_type,seat_count,`row_count`,col_count) " +
                        (size == 56 ? "VALUES (1,'G1',1,'2',40,8,5),(2,'G1',2,'1',16,4,4)"
                                : "SELECT x,'G1',x,'2',100,20,5 FROM system_range(1,10)"));
                measure(test, "train_seat", size, test::generateSeats);
                measure(test, "daily_train_carriage", size == 56 ? 2 : 10, test::generateCarriages);
            }
        } finally {
            test.close();
        }
    }

    // 模拟缺失模板和新日期，清表与逐轮行数核验不计时。
    private void measure(TrainLayoutGenerationTest test, String table, int count, Runnable operation) {
        long[] times = new long[31];
        for (int i = -30; i < times.length; i++) {
            test.jdbc.execute("TRUNCATE TABLE " + table);
            long start = System.nanoTime();
            operation.run();
            if (i >= 0) times[i] = System.nanoTime() - start;
            assertEquals(count, test.jdbc.queryForObject("SELECT COUNT(*) FROM " + table, Integer.class));
        }
        Arrays.sort(times);
        // 在计时外另跑一次，读取 H2 的实际语句计数，避免把 JDBC 调用数当成写入条数。
        test.jdbc.execute("TRUNCATE TABLE " + table);
        test.jdbc.execute("SET QUERY_STATISTICS TRUE");
        operation.run();
        int writes = test.jdbc.queryForObject("""
                SELECT SUM(execution_count) FROM information_schema.query_statistics
                WHERE LOWER(sql_statement) LIKE ?
                """, Integer.class, "insert into " + table + " %");
        test.jdbc.execute("SET QUERY_STATISTICS FALSE");
        System.out.printf(Locale.ROOT, "LAYOUT %s n=%d writes=%d P50=%.3f P95=%.3f ms%n",
                table, count, writes, times[15]/1e6, times[29]/1e6);
    }
}
