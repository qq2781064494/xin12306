package com.wei.xin12306.business.service;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import com.zaxxer.hikari.HikariDataSource;
import com.wei.xin12306.business.mapper.TrainMapper;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDate;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** 只接受本机、已标记的独立 MySQL 夹具库；显式 -Dtest=TimetableDatabaseBenchmark。 */
class TimetableDatabaseBenchmark {
    private static final LocalDate DAY = LocalDate.of(2031, 2, 1);
    private static final String[] DAILY = {"daily_train", "daily_train_station", "daily_train_carriage",
            "daily_train_seat", "daily_train_ticket", "sk_token", "sk_token_shard"};
    private static final String[] TEMPLATES = {"train_seat", "train_carriage", "train_station", "train"};
    private static final String[] MODES = {"cold", "templates", "half"};
    private static final String CODES = java.util.stream.IntStream.rangeClosed(1001, 1040)
            .mapToObj(n -> "'G" + n + "'").collect(java.util.stream.Collectors.joining(",", "(", ")"));

    @Test void writeDailyInventory() throws Exception {
        assertEquals("Asia/Shanghai", java.time.ZoneId.systemDefault().getId(), "请用 -Duser.timezone=Asia/Shanghai");
        var root = (Logger) LoggerFactory.getLogger(Logger.ROOT_LOGGER_NAME);
        var level = root.getLevel();
        try (var source = new HikariDataSource()) {
            root.setLevel(Level.WARN);
            int port = Integer.parseInt(System.getenv("BENCH_MYSQL_PORT"));
            assertTrue(port > 0 && port <= 65535);
            source.setJdbcUrl("jdbc:mysql://127.0.0.1:" + port + "/bench?useSSL=false&serverTimezone=Asia/Shanghai");
            source.setUsername("bench");
            source.setPassword(Files.readString(Path.of(System.getenv("BENCH_PASSWORD_FILE"))).strip());
            source.setMaximumPoolSize(1);
            source.setConnectionInitSql("SET time_zone = '+08:00'");
            var jdbc = new JdbcTemplate(source);
            checkFixture(jdbc);
            var fixture = TimetableWriteBenchmark.fixture(jdbc);
            var service = fixture.service();
            var tx = fixture.tx();
            // 每轮按相同顺序准备三种输入；首次构建的编组成为随后两种模式的模板。
            tx.executeWithoutResult(status -> {
                clear(jdbc, false);
                for (String table : TEMPLATES) jdbc.update("DELETE FROM " + table + " WHERE " + key(table) + " IN " + CODES);
                seed(jdbc);
            });
            long[][] samples = new long[MODES.length][7];
            for (int round = -3; round < 7; round++) {
                for (int mode = 0; mode < MODES.length; mode++) {
                    boolean cold = mode == 0, half = mode == 2;
                    tx.executeWithoutResult(status -> {
                        clear(jdbc, half);
                        if (cold) {
                            jdbc.update("DELETE FROM train_seat WHERE train_code IN " + CODES);
                            jdbc.update("DELETE FROM train_carriage WHERE train_code IN " + CODES);
                        }
                    });
                    check(jdbc, cold ? 0 : 80, "SELECT COUNT(*) FROM train_carriage");
                    check(jdbc, cold ? 0 : 2240, "SELECT COUNT(*) FROM train_seat");
                    var kept = jdbc.queryForList("SELECT id FROM daily_train_ticket ORDER BY id", Long.class);
                    assertEquals(half ? 900 : 0, kept.size());
                    var updates = new ArrayList<DailyTrainService.GenerationProgress>();
                    long started = System.nanoTime();
                    var result = service.generateWindow(DAY, 1, updates::add);
                    long elapsed = System.nanoTime() - started;
                    if (round >= 0) samples[mode][round] = elapsed;
                    assertEquals(new DailyTrainService.GenerationProgress(40, 40, half ? 20 : 40,
                            half ? 20 : 0, 0, "G1040", null), result);
                    assertEquals(41, updates.size());
                    assertEquals(result, updates.get(40));
                    if (half) assertEquals(kept, jdbc.queryForList(
                            "SELECT id FROM daily_train_ticket WHERE train_code <= 'G1020' ORDER BY id", Long.class));
                    verify(jdbc);
                    // 跨日模板会使窗口向前多生成一天；另起真实单趟事务，校验后回滚，避免污染下次计时。
                    tx.executeWithoutResult(status -> {
                        status.setRollbackOnly();
                        jdbc.update("""
                                UPDATE train_station SET in_time='23:59:00', out_time='00:01:00',
                                stop_time='00:02:00', departure_day_offset=1 WHERE train_code='G1040' AND `index`=9
                                """);
                        jdbc.update("""
                                UPDATE train_station SET in_time='00:10:00', arrival_day_offset=1,
                                departure_day_offset=1 WHERE train_code='G1040' AND `index`=10
                                """);
                        var train = fixture.session().getMapper(TrainMapper.class).selectByPrimaryKey(1040L);
                        assertTrue(service.genDailyTrain(TimetableTime.date(DAY.plusDays(1)), train));
                        check(jdbc, 1, """
                                SELECT COUNT(*) FROM daily_train_ticket WHERE train_code='G1040' AND `date`='2031-02-02'
                                AND start_index=8 AND end_index=10 AND departure_date='2031-02-02'
                                AND arrival_date='2031-02-03' AND yz_price=80.73
                                """);
                        check(jdbc, 1, """
                                SELECT COUNT(*) FROM daily_train_ticket WHERE train_code='G1040' AND `date`='2031-02-02'
                                AND start_index=9 AND end_index=10 AND departure_date='2031-02-03'
                                AND arrival_date='2031-02-03' AND yz_price=0.81 AND edz=40
                                """);
                    });
                    check(jdbc, 40, "SELECT COUNT(*) FROM daily_train");
                }
            }
            for (int i = 0; i < samples.length; i++) {
                long[] sorted = samples[i].clone();
                Arrays.sort(sorted);
                System.out.println("mode=" + MODES[i] + " samples(ns)=" + Arrays.toString(samples[i])
                        + " median(ns)=" + sorted[3]);
            }
        } finally {
            root.setLevel(level);
        }
    }

    private static String key(String table) {
        return table.equals("train") || table.equals("daily_train") ? "code" : "train_code";
    }

    private static void check(JdbcTemplate jdbc, int expected, String sql) {
        assertEquals(expected, jdbc.queryForObject(sql, Integer.class), sql);
    }

    private static void checkFixture(JdbcTemplate jdbc) {
        // 在第一条 DML 之前验证唯一标记和夹具边界，不接受混有其他日期、车次或真实订单的库。
        assertEquals("bench", jdbc.queryForObject("SELECT DATABASE()", String.class));
        assertEquals(List.of("timetable-write-v1"), jdbc.queryForList("SELECT fixture FROM bench_marker", String.class));
        check(jdbc, 0, "SELECT COUNT(*) FROM confirm_order");
        for (String table : TEMPLATES) {
            check(jdbc, 0, "SELECT COUNT(*) FROM " + table + " WHERE " + key(table) + " NOT IN " + CODES);
        }
        for (String table : DAILY) {
            check(jdbc, 0, "SELECT COUNT(*) FROM " + table + " WHERE " + key(table)
                    + " NOT IN " + CODES + " OR `date` <> '2031-02-01'");
        }
    }

    private static void clear(JdbcTemplate jdbc, boolean half) {
        for (String table : DAILY) {
            String key = key(table);
            jdbc.update("DELETE FROM " + table + " WHERE `date`='2031-02-01' AND " + key + " IN " + CODES
                    + (half ? " AND " + key + " > 'G1020'" : ""));
        }
    }

    private static void seed(JdbcTemplate jdbc) {
        var trains = new ArrayList<Object[]>();
        var stations = new ArrayList<Object[]>();
        for (int id = 1001; id <= 1040; id++) {
            String code = "G" + id;
            trains.add(new Object[]{id, code});
            for (int i = 1; i <= 10; i++) {
                var clock = java.time.LocalTime.of(8, 0).plusMinutes(10L * (i - 1));
                stations.add(new Object[]{id * 100 + i, code, i, "S" + i, "S" + i,
                        i == 1 ? null : java.sql.Time.valueOf(clock),
                        i == 10 ? null : java.sql.Time.valueOf(clock.plusMinutes(1))});
            }
        }
        jdbc.batchUpdate("""
                INSERT INTO train(id,code,type,`start`,start_pinyin,start_time,`end`,end_pinyin,end_time)
                VALUES(?,?,'G','S1','S1','08:01:00','S10','S10','09:30:00')
                """, trains);
        jdbc.batchUpdate("""
                INSERT INTO train_station(id,train_code,`index`,name,name_pinyin,in_time,out_time)
                VALUES(?,?,?,?,?,?,?)
                """, stations);
    }

    private static void verify(JdbcTemplate jdbc) {
        int[] totals = {40, 400, 80, 2240, 1800, 40, 1280};
        for (int i = 0; i < DAILY.length; i++) {
            check(jdbc, totals[i], "SELECT COUNT(*) FROM " + DAILY[i]);
            check(jdbc, 40, "SELECT COUNT(*) FROM (SELECT " + key(DAILY[i]) + " FROM " + DAILY[i] +
                    " WHERE `date`='2031-02-01' GROUP BY " + key(DAILY[i]) + " HAVING COUNT(*)=" + totals[i] / 40 + ") t");
        }
        check(jdbc, 40, """
                SELECT COUNT(*) FROM daily_train WHERE type='G' AND `start`='S1' AND `end`='S10'
                AND start_time='08:01:00' AND end_time='09:30:00'
                """);
        check(jdbc, 400, """
                SELECT COUNT(*) FROM daily_train_station WHERE km IS NULL AND arrival_day_offset=0
                AND departure_day_offset=0 AND name=CONCAT('S',`index`) AND name_pinyin=name
                """);
        check(jdbc, 80, """
                SELECT COUNT(*) FROM daily_train_carriage
                WHERE (`index`=1 AND seat_type='2' AND seat_count=40 AND row_count=8 AND col_count=5)
                   OR (`index`=2 AND seat_type='1' AND seat_count=16 AND row_count=4 AND col_count=4)
                """);
        check(jdbc, 2240, """
                SELECT COUNT(*) FROM daily_train_seat WHERE sell='0000000000'
                AND ((carriage_index=1 AND seat_type='2' AND carriage_seat_index BETWEEN 1 AND 40
                      AND col=SUBSTR('ABCDF',MOD(carriage_seat_index-1,5)+1,1) AND `row`=LPAD(CEIL(carriage_seat_index/5),2,'0'))
                  OR (carriage_index=2 AND seat_type='1' AND carriage_seat_index BETWEEN 1 AND 16
                      AND col=SUBSTR('ACDF',MOD(carriage_seat_index-1,4)+1,1) AND `row`=LPAD(CEIL(carriage_seat_index/4),2,'0')))
                """);
        check(jdbc, 2240, "SELECT COUNT(DISTINCT train_code,carriage_index,carriage_seat_index) FROM daily_train_seat");
        // 每段运行 9 分钟，模拟计价里程 4.5；G 系数 1.2，零库存的三种席别也有准确价格。
        check(jdbc, 1800, """
                SELECT COUNT(*) FROM daily_train_ticket WHERE departure_date=`date` AND arrival_date=`date`
                AND start_index>=1 AND start_index<end_index AND end_index<=10
                AND `start`=CONCAT('S',start_index) AND `end`=CONCAT('S',end_index)
                AND ydz=16 AND edz=40 AND rw=0 AND yw=0 AND yz=0
                AND ydz_price=(end_index-start_index)*2.16 AND edz_price=(end_index-start_index)*1.62
                AND rw_price=(end_index-start_index)*3.24 AND yw_price=(end_index-start_index)*2.70
                AND yz_price=(end_index-start_index)*0.81
                """);
        check(jdbc, 40, "SELECT COUNT(*) FROM sk_token WHERE `count`=0");
        check(jdbc, 1280, """
                SELECT COUNT(*) FROM sk_token_shard WHERE shard_no BETWEEN 0 AND 31
                AND remaining=IF(shard_no<16,18,17)
                """);
        check(jdbc, 22400, "SELECT SUM(remaining) FROM sk_token_shard");
    }
}
