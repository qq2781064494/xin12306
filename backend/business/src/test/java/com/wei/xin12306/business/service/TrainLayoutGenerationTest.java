package com.wei.xin12306.business.service;

import com.wei.xin12306.business.mapper.*;
import org.h2.jdbcx.JdbcConnectionPool;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Date;
import java.util.List;
import java.util.UUID;
import java.util.regex.Pattern;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

/** 用正式建表字段与真实 Mapper 验证生成顺序、日范围和失败回滚，不启动应用。 */
class TrainLayoutGenerationTest {
    private final JdbcConnectionPool db = JdbcConnectionPool.create("jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL", "sa", "");
    final JdbcTemplate jdbc = new JdbcTemplate(db);
    private final TransactionTemplate tx = new TransactionTemplate(new DataSourceTransactionManager(db));
    private final TrainSeatService seats = new TrainSeatService();
    private final DailyTrainCarriageService daily = new DailyTrainCarriageService();
    private final Date day = Date.valueOf("2031-02-01");

    @BeforeEach
    void setup() throws Exception {
        String schema = Files.readString(Path.of("../sql/business.sql"));
        for (String name : List.of("train_carriage", "train_seat", "daily_train_carriage")) {
            var create = Pattern.compile("(?is)create table `" + name + "` .*?\\) engine").matcher(schema);
            assertTrue(create.find(), name);
            jdbc.execute(create.group().replace(" engine", ""));
        }
        var factory = new SqlSessionFactoryBean();
        factory.setDataSource(db);
        factory.setMapperLocations(new ClassPathResource("mapper/TrainSeatMapper.xml"),
                new ClassPathResource("mapper/TrainCarriageMapper.xml"),
                new ClassPathResource("mapper/DailyTrainCarriageMapper.xml"));
        var session = new SqlSessionTemplate(factory.getObject());
        var source = new TrainCarriageService();
        setField(source, "trainCarriageMapper", session.getMapper(TrainCarriageMapper.class));
        setField(seats, "trainCarriageService", source);
        setField(seats, "trainSeatMapper", session.getMapper(TrainSeatMapper.class));
        setField(daily, "trainCarriageService", source);
        setField(daily, "dailyTrainCarriageMapper", session.getMapper(DailyTrainCarriageMapper.class));
    }

    @AfterEach
    void close() { db.dispose(); }

    void generateSeats() { tx.executeWithoutResult(s -> seats.genTrainSeat("G1")); }
    void generateCarriages() { tx.executeWithoutResult(s -> daily.genDaily(day, "G1")); }

    @Test
    void templateOrderAndDailyScopeSurviveBatchBoundaries() {
        // 故意先插入三号车厢，二等座横跨 256 行边界，一等座从本车厢 1 号座重新计数。
        jdbc.update("""
                INSERT INTO train_carriage(id,train_code,`index`,seat_type,seat_count,`row_count`,col_count)
                VALUES (1,'G1',3,'1',4,1,4),(2,'G1',1,'5',5,1,5),(3,'G1',2,'2',255,51,5)
                """);
        generateSeats();
        var rows = seats.selectByTrainCode("G1");
        assertEquals(264, rows.size());
        for (int i = 0; i < rows.size(); i++) {
            var seat = rows.get(i);
            int carriage = i < 5 ? 1 : i < 260 ? 2 : 3;
            int number = i - (carriage == 1 ? 0 : carriage == 2 ? 5 : 260);
            var cols = carriage == 3 ? "ACDF" : "ABCDF";
            assertEquals(carriage, seat.getCarriageIndex());
            assertEquals(number + 1, seat.getCarriageSeatIndex());
            assertEquals("521".substring(carriage - 1, carriage), seat.getSeatType());
            assertEquals("%02d".formatted(number / cols.length() + 1), seat.getRow());
            assertEquals(String.valueOf(cols.charAt(number % cols.length())), seat.getCol());
            assertNotNull(seat.getCreateTime());
            assertEquals(seat.getCreateTime(), seat.getUpdateTime());
        }
        tx.executeWithoutResult(s -> daily.genDaily(Date.valueOf("2031-02-02"), "G1"));
        generateCarriages();
        assertEquals(List.of(5, 255, 4), jdbc.queryForList(
                "SELECT seat_count FROM daily_train_carriage WHERE `date`=? ORDER BY id", Integer.class, day));
        jdbc.update("DELETE FROM train_carriage");
        generateCarriages();
        assertEquals(3, jdbc.queryForObject("SELECT COUNT(*) FROM daily_train_carriage", Integer.class));
        assertTrue(daily.selectBySeatType(day, "G1", "2").isEmpty());
    }

    @Test
    void failedLastBatchRestoresOriginalTemplateAndDailyRows() {
        // 先生成可识别的旧数据。追加车厢后，仅最后一批写入会触发数据库约束。
        jdbc.update("INSERT INTO train_carriage(id,train_code,`index`,seat_type,seat_count,`row_count`,col_count)"
                + " VALUES (1,'G1',1,'2',5,1,5)");
        generateSeats();
        generateCarriages();
        var oldSeats = jdbc.queryForList("SELECT * FROM train_seat ORDER BY id");
        var oldCarriages = jdbc.queryForList("SELECT * FROM daily_train_carriage");
        jdbc.update("INSERT INTO train_carriage(id,train_code,`index`,seat_type,seat_count,`row_count`,col_count)"
                + " SELECT x,'G1',x,'2',5,1,5 FROM system_range(2,257)");
        jdbc.execute("ALTER TABLE train_seat ADD CHECK(carriage_index < 257)");
        jdbc.execute("ALTER TABLE daily_train_carriage ADD CHECK(`index` < 257)");
        assertThrows(DataIntegrityViolationException.class, this::generateSeats);
        assertThrows(DataIntegrityViolationException.class, this::generateCarriages);
        assertEquals(oldSeats, jdbc.queryForList("SELECT * FROM train_seat ORDER BY id"));
        assertEquals(oldCarriages, jdbc.queryForList("SELECT * FROM daily_train_carriage"));
    }
}
