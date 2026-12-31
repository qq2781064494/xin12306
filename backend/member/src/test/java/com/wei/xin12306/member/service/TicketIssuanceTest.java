package com.wei.xin12306.member.service;

import com.wei.xin12306.common.req.MemberTicketBatchReq;
import com.wei.xin12306.common.req.MemberTicketReq;
import com.wei.xin12306.member.mapper.TicketMapper;
import org.h2.jdbcx.JdbcConnectionPool;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.aop.framework.ProxyFactory;
import org.springframework.core.io.ClassPathResource;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.annotation.AnnotationTransactionAttributeSource;
import org.springframework.transaction.interceptor.TransactionInterceptor;

import java.sql.Date;
import java.sql.Time;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.*;

/** 按生产注解启用事务，真实执行 Mapper 和回执 SQL；每个用例单独使用 H2。 */
class TicketIssuanceTest {
    private final JdbcConnectionPool db = JdbcConnectionPool.create(
            "jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL", "sa", "");
    final JdbcTemplate jdbc = new JdbcTemplate(db);
    TicketService service;

    @BeforeEach
    void prepare() throws Exception {
        jdbc.execute("CREATE TABLE ticket_receipt(order_id BIGINT PRIMARY KEY, payload_hash CHAR(64) NOT NULL,"
                + "created_at TIMESTAMP(3) NOT NULL, state CHAR(1) DEFAULT 'S' NOT NULL)");
        jdbc.execute("""
                CREATE TABLE ticket(id BIGINT PRIMARY KEY, member_id BIGINT NOT NULL, passenger_id BIGINT NOT NULL,
                passenger_name VARCHAR(20), train_date DATE NOT NULL, departure_date DATE, arrival_date DATE,
                train_code VARCHAR(20) NOT NULL, carriage_index INT NOT NULL, seat_row CHAR(2) NOT NULL,
                seat_col CHAR(1) NOT NULL, start_station VARCHAR(20) NOT NULL, start_time TIME NOT NULL,
                end_station VARCHAR(20) NOT NULL, end_time TIME NOT NULL, seat_type CHAR(1) NOT NULL,
                create_time TIMESTAMP(3), update_time TIMESTAMP(3), INDEX member_id_index(member_id))
                """);
        var factory = new SqlSessionFactoryBean();
        factory.setDataSource(db);
        factory.setMapperLocations(new ClassPathResource("mapper/TicketMapper.xml"));
        var mapper = new SqlSessionTemplate(factory.getObject()).getMapper(TicketMapper.class);
        service = new TicketService();
        ReflectionTestUtils.setField(service, "jdbc", jdbc);
        ReflectionTestUtils.setField(service, "ticketMapper", mapper);
        var proxy = new ProxyFactory(service);
        var tx = new TransactionInterceptor();
        tx.setTransactionManager(new DataSourceTransactionManager(db));
        tx.setTransactionAttributeSource(new AnnotationTransactionAttributeSource());
        proxy.addAdvice(tx);
        service = (TicketService) proxy.getProxy();
    }

    @AfterEach
    void close() { db.dispose(); }

    @Test
    void sameColumnsAndPassengerOrderAcrossAllThreeWrites() {
        var batch = request(11, 5);
        // 分别模拟旧载荷缺失出发日或到达日，不允许修改已参与摘要计算的原请求。
        batch.getTickets().get(0).setDepartureDate(null);
        batch.getTickets().get(4).setArrivalDate(null);
        batch.getTickets().forEach(service::save);
        service.saveBatch(batch);
        batch.setOrderId(12L);
        service.saveOrders(List.of(batch));
        var rows = jdbc.queryForList("SELECT * FROM ticket ORDER BY id");
        assertEquals(15, rows.size());
        // 票号和两种时钟各自生成，其他字段（包括跨日日期与时分秒）必须逐列相同。
        rows.forEach(row -> {
            assertNotNull(row.remove("id"));
            assertNotNull(row.remove("create_time"));
            assertNotNull(row.remove("update_time"));
        });
        assertEquals(rows.subList(0, 5), rows.subList(5, 10));
        assertEquals(rows.subList(0, 5), rows.subList(10, 15));
        assertNull(batch.getTickets().get(0).getDepartureDate());
        assertNull(batch.getTickets().get(4).getArrivalDate());
    }

    @Test
    void replayAcrossDispatchModesNeverDuplicatesTicketsOrReopensClosedOrders() {
        var first = request(11, 1);
        var second = request(12, 2);
        service.saveBatch(first);
        service.saveOrders(List.of(first, second));
        service.saveBatch(second);
        assertTrue(service.closeUnissued(11L));
        assertFalse(service.closeUnissued(13L));
        first.getTickets().get(0).setSeatRow("09");
        assertEquals("Order replay payload differs", assertThrows(IllegalArgumentException.class,
                () -> service.saveBatch(first)).getMessage());
        assertEquals("Order was closed before issuance", assertThrows(IllegalArgumentException.class,
                () -> service.saveBatch(request(13, 2))).getMessage());
        assertEquals(List.of("S", "S", "C"), jdbc.queryForList(
                "SELECT state FROM ticket_receipt ORDER BY order_id", String.class));
        assertEquals(3, jdbc.queryForObject("SELECT COUNT(*) FROM ticket", Integer.class));
    }

    @Test
    void failedPassengerRollsBackReceiptAndAllTicketsBeforeRetry() {
        var failed = request(11, 5);
        failed.getTickets().get(4).setSeatCol("AA");
        assertThrows(DataIntegrityViolationException.class, () -> service.saveBatch(failed));
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM ticket", Integer.class));
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM ticket_receipt", Integer.class));
        service.saveBatch(request(11, 5));
        assertEquals(5, jdbc.queryForObject("SELECT COUNT(*) FROM ticket", Integer.class));
    }

    @Test
    void concurrentDeliveryCommitsOneReceipt() throws Exception {
        var gate = new CyclicBarrier(2);
        var workers = Executors.newFixedThreadPool(2);
        try {
            var deliveries = IntStream.range(0, 2).mapToObj(i -> workers.submit(() -> {
                gate.await(5, TimeUnit.SECONDS);
                service.saveBatch(request(11, 2));
                return true;
            })).toList();
            for (var result : deliveries) { assertTrue(result.get(10, TimeUnit.SECONDS)); }
        } finally {
            workers.shutdownNow();
        }
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM ticket_receipt", Integer.class));
        assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM ticket", Integer.class));
    }

    static MemberTicketBatchReq request(long id, int size) {
        var request = new MemberTicketBatchReq();
        request.setOrderId(id);
        request.setTickets(IntStream.range(0, size).mapToObj(i -> {
            var t = new MemberTicketReq();
            t.setMemberId(10L);
            t.setPassengerId(31L + i);
            t.setPassengerName("乘客" + i);
            t.setTrainDate(Date.valueOf("2026-12-20"));
            t.setDepartureDate(Date.valueOf("2026-12-21"));
            t.setArrivalDate(Date.valueOf("2026-12-22"));
            t.setTrainCode("G101");
            t.setCarriageIndex(1);
            t.setSeatRow("0" + (i + 1));
            t.setSeatCol("A");
            t.setStartStation("甲站");
            t.setStartTime(Time.valueOf("23:30:00"));
            t.setEndStation("乙站");
            t.setEndTime(Time.valueOf("00:10:00"));
            t.setSeatType("2");
            return t;
        }).toList());
        return request;
    }
}
