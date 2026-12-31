package com.wei.xin12306.business.service;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import jakarta.annotation.Resource;
import org.h2.jdbcx.JdbcConnectionPool;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.slf4j.LoggerFactory;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDate;
import java.util.*;
import java.util.regex.Pattern;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

/** 显式运行 -Dtest=TimetableWriteBenchmark。仅在 H2 内存库读写，覆盖实际 Mapper 与逐趟事务。 */
class TimetableWriteBenchmark {
    private static final String[] TABLES = {"daily_train", "daily_train_station", "daily_train_carriage",
            "daily_train_seat", "daily_train_ticket", "sk_token", "sk_token_shard"};

    @Test void writeDailyInventory() throws Exception {
        var source = JdbcConnectionPool.create("jdbc:h2:mem:" + UUID.randomUUID()
                + ";MODE=MySQL;TIME ZONE=Asia/Shanghai", "sa", "");
        var root = (Logger) LoggerFactory.getLogger(Logger.ROOT_LOGGER_NAME);
        var level = root.getLevel();
        try {
            root.setLevel(Level.WARN);
            var jdbc = new JdbcTemplate(source);
            setup(jdbc);
            var service = fixture(jdbc).service();
            // 预置固定编组；首个新运行日和有半数已生成实例的补跑，均保留完整七张表写入。
            var day = LocalDate.of(2031, 2, 1);
            assertEquals(40, service.generateWindow(day, 1, p -> {}).created());
            long[][] times = new long[2][11];
            for (int round = -6; round < times[0].length; round++) {
                for (int mode = 0; mode < 2; mode++) {
                    for (String table : TABLES) {
                        var code = table.equals("daily_train") ? "code" : "train_code";
                        jdbc.execute(mode == 0 ? "TRUNCATE TABLE " + table :
                                "DELETE FROM " + table + " WHERE " + code + " > 'G1020'");
                    }
                    var updates = new ArrayList<DailyTrainService.GenerationProgress>();
                    long start = System.nanoTime();
                    var result = service.generateWindow(day, 1, updates::add);
                    if (round >= 0) { times[mode][round] = System.nanoTime() - start; }
                    assertEquals(new DailyTrainService.GenerationProgress(40, 40, 40 - mode * 20, mode * 20, 0, "G1040", null), result);
                    assertEquals(41, updates.size());
                    int[] sizes = {40, 400, 80, 2240, 1800, 40, 1280};
                    for (int i = 0; i < TABLES.length; i++) {
                        assertEquals(sizes[i], jdbc.queryForObject("SELECT COUNT(*) FROM " + TABLES[i], Integer.class), TABLES[i]);
                    }
                    assertEquals(2240, jdbc.queryForObject("SELECT COUNT(*) FROM daily_train_seat WHERE sell='0000000000'", Integer.class));
                    assertEquals(1800, jdbc.queryForObject("SELECT COUNT(*) FROM daily_train_ticket WHERE edz=40 AND ydz=16", Integer.class));
                    assertEquals(22400, jdbc.queryForObject("SELECT SUM(remaining) FROM sk_token_shard", Integer.class));
                }
            }
            // 强制最后一步写入失败，检查本趟已写入的站、车厢、座位、余票和令牌均回滚。
            jdbc.execute("ALTER TABLE sk_token_shard ADD CONSTRAINT first_day CHECK (`date`='2031-02-01')");
            assertThrows(org.springframework.dao.DataIntegrityViolationException.class,
                    () -> service.generateWindow(day.plusDays(1), 1, p -> {}));
            for (String table : TABLES) {
                assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM " + table +
                        " WHERE `date`='2031-02-02'", Integer.class), table);
            }
            for (int i = 0; i < times.length; i++) {
                Arrays.sort(times[i]);
                System.out.println("writes=" + (40-i*20) + " samples(ns)=" + Arrays.toString(times[i]));
            }
        } finally {
            root.setLevel(level);
            source.dispose();
        }
    }

    // 两种数据库共用真实 Mapper 和连接绑定，确保执行的是相同的生产方法。
    record Fixture(DailyTrainService service, SqlSessionTemplate session, TransactionTemplate tx) {}

    static Fixture fixture(JdbcTemplate jdbc) throws Exception {
        var source = Objects.requireNonNull(jdbc.getDataSource());
        var tx = new TransactionTemplate(new DataSourceTransactionManager(source));
        var factory = new SqlSessionFactoryBean();
        factory.setDataSource(source);
        factory.setMapperLocations(Arrays.stream(new String[]{"Train", "TrainStation", "TrainCarriage", "TrainSeat",
                "DailyTrain", "DailyTrainStation", "DailyTrainCarriage", "DailyTrainSeat", "DailyTrainTicket", "SkToken"})
                .map(name -> new ClassPathResource("mapper/" + name + "Mapper.xml")).toArray(ClassPathResource[]::new));
        var session = new SqlSessionTemplate(factory.getObject());
        var service = new DailyTrainService();
        // 不启动应用；只注入生成路径需要的依赖。
        var services = List.of(service, new DailyTrainStationService(), new DailyTrainCarriageService(),
                new DailyTrainSeatService(), new DailyTrainTicketService(), new TrainService(), new TrainStationService(),
                new TrainCarriageService(), new TrainSeatService(), new SkTokenService(), jdbc,
                tx);
        for (Object target : services) {
            for (var field : target.getClass().getDeclaredFields()) {
                if (!field.isAnnotationPresent(Resource.class)) { continue; }
                var type = field.getType();
                if (type.getSimpleName().endsWith("Mapper")) {
                    setField(target, field.getName(), session.getMapper(type));
                } else {
                    services.stream().filter(type::isInstance).findFirst()
                            .ifPresent(value -> setField(target, field.getName(), value));
                }
            }
        }
        return new Fixture(service, session, tx);
    }

    private void setup(JdbcTemplate jdbc) throws Exception {
        // 抽取白名单表的建表语句，适配 H2 的字符集、数值类型和索引命名约束。
        String sql = Files.readString(Path.of("../sql/business.sql"));
        for (var name : List.of("train", "train_station", "train_carriage", "train_seat", "daily_train",
                "daily_train_station", "daily_train_carriage", "daily_train_seat", "daily_train_ticket", "sk_token")) {
            var create = Pattern.compile("(?is)create table `" + name + "` .*?\\) engine").matcher(sql);
            assertTrue(create.find(), name);
            jdbc.execute(create.group().replace(" engine", "").replace("character set ascii", "")
                    .replace("collate ascii_bin", "").replace(" unsigned", "")
                    .replaceAll("key `([^`]+)`", "key `" + name + "_$1`"));
        }
        jdbc.execute("CREATE INDEX template_seats ON train_seat(train_code)");
        jdbc.execute("CREATE INDEX daily_seats ON daily_train_seat(`date`, train_code,seat_type)");
        jdbc.execute("CREATE TABLE confirm_order(`date` DATE, train_code VARCHAR(20))");
        jdbc.execute("CREATE TABLE sk_token_shard(`date` DATE,train_code VARCHAR(20),shard_no INT,"
                + "remaining INT,PRIMARY KEY(`date`,train_code,shard_no))");
        jdbc.execute("""
                INSERT INTO train(id,code,type,`start`,start_pinyin,start_time,`end`,end_pinyin,end_time)
                SELECT x,CONCAT('G',x),'G','S1','S1','08:00:00','S10','S10','09:30:00' FROM SYSTEM_RANGE(1001,1040)
                """);
        jdbc.execute("""
                INSERT INTO train_station(id,train_code,`index`,name,name_pinyin,in_time,out_time)
                SELECT id*100+x,code,x,CONCAT('S',x),CONCAT('S',x),
                       DATEADD('MINUTE',10*x,TIME '07:50:00'), DATEADD('MINUTE',10*x+1,TIME '07:50:00')
                FROM train CROSS JOIN SYSTEM_RANGE(1,10)
                """);
    }
}
