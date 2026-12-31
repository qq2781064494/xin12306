package com.wei.xin12306.business.service;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import com.wei.xin12306.business.domain.Train;
import org.h2.jdbcx.JdbcConnectionPool;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.LocalDate;
import java.util.Arrays;
import java.util.List;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;

/** 显式运行 -Dtest=TimetableWindowBenchmark；完整日批重跑，使用本进程的 H2，不访问业务库。 */
class TimetableWindowBenchmark {
    @Test void rerunCompleteWindow() {
        var source = JdbcConnectionPool.create("jdbc:h2:mem:" + UUID.randomUUID()
                + ";MODE=MySQL;TIME ZONE=Asia/Shanghai", "sa", "");
        var logger = (Logger) LoggerFactory.getLogger("org.springframework");
        var level = logger.getLevel();
        try {
            logger.setLevel(Level.WARN);
            var jdbc = new JdbcTemplate(source);
            var today = LocalDate.of(2031, 1, 1);
            // 15 个售票日加前一日始发的跨夜车；只造本次存在性判断需要的表和唯一索引。
            jdbc.execute("CREATE TABLE train(id BIGINT PRIMARY KEY, code VARCHAR(20) UNIQUE)");
            jdbc.execute("INSERT INTO train SELECT x, CONCAT('G',x) FROM SYSTEM_RANGE(1001,1500)");
            jdbc.execute("CREATE TABLE train_station(arrival_day_offset INT, departure_day_offset INT)");
            jdbc.execute("INSERT INTO train_station VALUES(0,0),(1,1)");
            jdbc.execute("CREATE TABLE daily_train(`date` DATE, code VARCHAR(20), UNIQUE(`date`,code))");
            for (int i = -1; i < 15; i++) {
                jdbc.update("INSERT INTO daily_train SELECT ?, code FROM train", java.sql.Date.valueOf(today.plusDays(i)));
            }
            var service = new DailyTrainService();
            ReflectionTestUtils.setField(service, "jdbc", jdbc);
            ReflectionTestUtils.setField(service, "transactionTemplate",
                    new TransactionTemplate(new DataSourceTransactionManager(source)));
            ReflectionTestUtils.setField(service, "trainService", new TrainService() {
                @Override public List<Train> selectAll() {
                    return jdbc.query("SELECT id,code FROM train ORDER BY code", (rs, n) -> {
                        var train = new Train();
                        train.setId(rs.getLong(1));
                        train.setCode(rs.getString(2));
                        return train;
                    });
                }
            });
            long[] samples = new long[11];
            for (int round = -5; round < samples.length; round++) {
                int[] updates = {0};
                long start = System.nanoTime();
                var result = service.generateWindow(today, 15, p -> updates[0]++);
                if (round >= 0) { samples[round] = System.nanoTime() - start; }
                assertEquals(8001, updates[0]);
                assertEquals(new DailyTrainService.GenerationProgress(8000, 8000, 0, 8000, 0, "G1500", null), result);
            }
            Arrays.sort(samples);
            System.out.printf("generateWindow median=%.3f ms; samples(ns)=%s%n",
                    samples[samples.length / 2] / 1e6, Arrays.toString(samples));
        } finally {
            logger.setLevel(level);
            source.dispose();
        }
    }
}
