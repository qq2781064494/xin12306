package com.wei.xin12306.business.service;

import com.alibaba.fastjson.JSON;
import com.wei.xin12306.business.domain.*;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import com.wei.xin12306.business.mapper.DailyTrainSeatMapper;
import com.wei.xin12306.business.mapper.cust.DailyTrainTicketMapperCust;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.req.MemberTicketBatchReq;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;
import org.springframework.transaction.support.TransactionTemplate;

import java.sql.Date;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.AdditionalAnswers.delegatesTo;
import static org.mockito.Mockito.*;
import static org.springframework.test.util.ReflectionTestUtils.getField;
import static org.springframework.test.util.ReflectionTestUtils.invokeMethod;
import static org.springframework.test.util.ReflectionTestUtils.setField;

/** 真实 H2 和 MyBatis 事务，只有提交后唤醒远程派发使用替身。 */
class SeatReservationTxnTest {
    private final SingleConnectionDataSource source = new SingleConnectionDataSource(
            "jdbc:h2:mem:;MODE=MySQL;NON_KEYWORDS=END", "sa", "", true);
    final JdbcTemplate jdbc = new JdbcTemplate(source);
    final TransactionTemplate tx = new TransactionTemplate(new DataSourceTransactionManager(source));
    final TicketOutboxService outbox = mock(TicketOutboxService.class);
    final AfterConfirmOrderService service = new AfterConfirmOrderService();
    final DailyTrainTicket route = new DailyTrainTicket();
    final ConfirmOrder order = new ConfirmOrder();
    final List<DailyTrainSeat> seats = new ArrayList<>();
    final List<ConfirmOrderTicketReq> tickets = new ArrayList<>();
    DailyTrainSeatMapper seatMapper;
    @AfterEach void close() { source.destroy(); }

    void prepare(int stops, int passengers) throws Exception {
        var factory = new SqlSessionFactoryBean();
        factory.setDataSource(source);
        factory.setMapperLocations(new ClassPathResource("mapper/DailyTrainSeatMapper.xml"),
                new ClassPathResource("mapper/ConfirmOrderMapper.xml"),
                new ClassPathResource("mapper/cust/DailyTrainTicketMapperCust.xml"));
        var session = new SqlSessionTemplate(factory.getObject());
        seatMapper = session.getMapper(DailyTrainSeatMapper.class);
        setField(service, "dailyTrainSeatMapper", seatMapper);
        setField(service, "dailyTrainTicketMapperCust", session.getMapper(DailyTrainTicketMapperCust.class));
        setField(service, "confirmOrderMapper", session.getMapper(ConfirmOrderMapper.class));
        setField(service, "jdbc", jdbc);
        setField(service, "ticketOutbox", outbox);
        jdbc.execute("CREATE TABLE confirm_order(id BIGINT PRIMARY KEY,status CHAR,update_time TIMESTAMP)");
        jdbc.execute("CREATE TABLE ticket_outbox(order_id BIGINT PRIMARY KEY,payload VARCHAR,next_attempt TIMESTAMP)");
        jdbc.execute("CREATE TABLE daily_train_station(date DATE,train_code VARCHAR,`index` INT)");
        jdbc.execute("CREATE TABLE daily_train_seat(id BIGINT PRIMARY KEY,date DATE,train_code VARCHAR,seat_type CHAR,"
                + "sell VARCHAR,update_time TIMESTAMP,carriage_index INT,carriage_seat_index INT,`row` VARCHAR,col CHAR)");
        jdbc.execute("CREATE TABLE daily_train_ticket(id BIGINT PRIMARY KEY,date DATE,train_code VARCHAR,"
                + "start_index INT,end_index INT,ydz INT,edz INT,rw INT,yw INT,yz INT,start VARCHAR,end VARCHAR,"
                + "start_time TIME,end_time TIME,departure_date DATE,arrival_date DATE)");
        jdbc.update("INSERT INTO confirm_order(id,status) VALUES(1,'P')");
        var day = Date.valueOf("2031-01-01");
        order.setId(1L);
        order.setDate(day);
        order.setTrainCode("T1");
        order.setStart("A");
        order.setEnd("B");
        order.setDailyTrainTicketId(2000L + stops - 1);
        route.setDate(day);
        route.setTrainCode("T1");
        route.setStartIndex(2);
        route.setEndIndex(stops - 1);
        for (int i = 1; i <= stops; i++) {
            jdbc.update("INSERT INTO daily_train_station VALUES(?,'T1',?)", day, i);
            for (int j = i + 1; j <= stops; j++) {
                jdbc.update("INSERT INTO daily_train_ticket VALUES(?,?,'T1',?,?,5,5,5,5,5,'A','B',"
                        + "'23:40:00','00:10:00','2031-01-02','2031-01-03')", 1000 * i + j, day, i, j);
            }
        }
        for (int i = 1; i <= passengers; i++) {
            var seat = new DailyTrainSeat();
            seat.setId((long) i);
            seat.setDate(day);
            seat.setTrainCode("T1");
            seat.setSeatType("2");
            seat.setSellBeforeUpdate("0".repeat(stops));
            seat.setSell("00" + "1".repeat(stops - 3) + "0");
            seats.add(seat);
            var req = new ConfirmOrderTicketReq();
            req.setPassengerId((long) i);
            tickets.add(req);
            jdbc.update("INSERT INTO daily_train_seat VALUES(?,?,'T1','2',?,NULL,1,?,'01','A')",
                    i, day, seat.getSellBeforeUpdate(), i);
        }
    }

    void reserve() {
        tx.executeWithoutResult(status -> {
            try { service.afterDoConfirm(route, seats, tickets, order); }
            catch (Exception e) { throw new IllegalStateException(e); }
        });
    }

    /** 功能测试替代目标站对读取；基准可直接传入真实的站对服务。 */
    private void sellAutomatic(DailyTrainSeatMapper observed, String... types) {
        var routes = mock(DailyTrainTicketService.class);
        route.setEdz(5);
        route.setYz(5);
        when(routes.selectByUnique(order.getDate(), "T1", "A", "B")).thenReturn(route);
        var confirm = automaticService(observed, routes, types);
        jdbc.update("UPDATE confirm_order SET status='I'");
        tx.executeWithoutResult(status -> invokeMethod(confirm, "sell", order));
    }

    ConfirmOrderService automaticService(DailyTrainSeatMapper observed, DailyTrainTicketService routes, String... types) {
        var selection = new DailyTrainSeatService();
        setField(selection, "dailyTrainSeatMapper", observed);
        var confirm = new ConfirmOrderService();
        setField(confirm, "confirmOrderMapper", getField(service, "confirmOrderMapper"));
        setField(confirm, "dailyTrainTicketService", routes);
        setField(confirm, "dailyTrainSeatService", selection);
        setField(confirm, "batchSeatReservation", new BatchSeatReservationService(jdbc, tx, observed, outbox));
        setField(confirm, "afterConfirmOrderService", service);
        var requests = new ArrayList<ConfirmOrderTicketReq>();
        for (var type : types) {
            var req = new ConfirmOrderTicketReq();
            req.setPassengerId(80L + requests.size());
            req.setSeatTypeCode(type);
            requests.add(req);
        }
        order.setTickets(JSON.toJSONString(requests));
        return confirm;
    }

    @Test void automaticGroupReadsOnceAndKeepsCarriageOrderAndNeighbouringTrips() throws Exception {
        prepare(6, 5);
        // 主键与车内顺序相反。第一候选已售，第二候选位图过短，余下座位的相邻区间已有乘客。
        jdbc.update("UPDATE daily_train_seat SET carriage_seat_index=8-id, `row`=CONCAT('0',id),sell='010001'");
        jdbc.update("INSERT INTO daily_train_seat VALUES(6,?,'T1','2','011110',NULL,1,1,'06','A'),"
                + "(7,?,'T1','2','0000',NULL,1,2,'07','A')", order.getDate(), order.getDate());
        var observed = mock(DailyTrainSeatMapper.class, delegatesTo(seatMapper));
        sellAutomatic(observed, "2", "2", "2", "2", "2");
        verify(observed, only()).selectFirstAvailable(order.getDate(), "T1", "2", 3, 3, List.of(), 5);
        var payload = JSON.parseObject(jdbc.queryForObject("SELECT payload FROM ticket_outbox", String.class),
                MemberTicketBatchReq.class);
        for (int i = 0; i < 5; i++) {
            assertEquals(80L + i, payload.getTickets().get(i).getPassengerId());
            assertEquals("0" + (5 - i), payload.getTickets().get(i).getSeatRow());
        }
        assertEquals(5, jdbc.queryForObject("SELECT COUNT(*) FROM daily_train_seat WHERE sell='011111'", Integer.class));
        assertEquals(0, jdbc.queryForObject("SELECT edz FROM daily_train_ticket WHERE id=2005", Integer.class));
        assertEquals("W", jdbc.queryForObject("SELECT status FROM confirm_order", String.class));
    }

    @Test void automaticShortageRollsBackClaimAndMixedTypesStillExcludeEarlierSeats() throws Exception {
        prepare(6, 4);
        var error = assertThrows(BusinessException.class, () -> sellAutomatic(seatMapper, "2", "2", "2", "2", "2"));
        assertEquals(BusinessExceptionEnum.CONFIRM_ORDER_TICKET_COUNT_ERROR, error.getE());
        assertEquals("I", jdbc.queryForObject("SELECT status FROM confirm_order", String.class));
        assertRolledBack();
        jdbc.update("UPDATE daily_train_seat SET seat_type='5' WHERE id=2");
        var observed = mock(DailyTrainSeatMapper.class, delegatesTo(seatMapper));
        sellAutomatic(observed, "2", "5", "2");
        var ordered = inOrder(observed);
        ordered.verify(observed).selectFirstAvailable(order.getDate(), "T1", "2", 3, 3, List.of(), 1);
        ordered.verify(observed).selectFirstAvailable(order.getDate(), "T1", "5", 3, 3, List.of(1L), 1);
        ordered.verify(observed).selectFirstAvailable(order.getDate(), "T1", "2", 3, 3, List.of(1L, 2L), 1);
        ordered.verifyNoMoreInteractions();
    }

    @Test void groupedSeatsAndOverlappingRangesRespectPassengerOrder() throws Exception {
        prepare(6, 4);
        seats.get(2).setSeatType("5");
        seats.get(3).setSellBeforeUpdate("010001");
        seats.get(3).setSell("011111");
        jdbc.update("UPDATE daily_train_seat SET seat_type='5' WHERE id=3");
        jdbc.update("UPDATE daily_train_seat SET sell='010001' WHERE id=4");
        // 选座请求可从最右侧乘客开始，取得座位锁的主键顺序不应影响输出。
        Collections.reverse(seats);
        Collections.reverse(tickets);
        reserve();
        jdbc.query("SELECT start_index,end_index,edz,yz FROM daily_train_ticket", rs -> {
            int from = rs.getInt(1), to = rs.getInt(2);
            boolean overlaps = from < 5 && to > 2;
            assertEquals(5 - (overlaps ? 2 : 0) - (from >= 2 && to <= 5 ? 1 : 0), rs.getInt(3));
            assertEquals(5 - (overlaps ? 1 : 0), rs.getInt(4));
        });
        var batch = JSON.parseObject(jdbc.queryForObject("SELECT payload FROM ticket_outbox", String.class),
                MemberTicketBatchReq.class);
        assertEquals(List.of(4L, 3L, 2L, 1L), batch.getTickets().stream().map(t -> t.getPassengerId()).toList());
        assertEquals("W", jdbc.queryForObject("SELECT status FROM confirm_order", String.class));
        verify(outbox).wakeAfterCommit();
    }

    @Test void stockFailureOrLateConflictRollsBackAllChanges() throws Exception {
        prepare(6, 2);
        // 两位乘客需要同一片库存，只有一张时不允许先成功一位。
        jdbc.update("UPDATE daily_train_ticket SET edz=1 WHERE id=1004");
        assertThrows(IllegalStateException.class, this::reserve);
        assertRolledBack();
        jdbc.update("UPDATE daily_train_ticket SET edz=5 WHERE id=1004");
        seats.get(1).setSellBeforeUpdate("000100");
        assertThrows(IllegalStateException.class, this::reserve);
        assertRolledBack();
        seats.get(1).setSellBeforeUpdate("000000");
        // 状态冲突发生在位图、余票和 outbox 都已写入之后。
        jdbc.update("UPDATE confirm_order SET status='C'");
        assertThrows(IllegalStateException.class, this::reserve);
        assertRolledBack();
        jdbc.update("DELETE FROM daily_train_ticket WHERE id=1004");
        jdbc.update("UPDATE confirm_order SET status='P'");
        assertThrows(IllegalStateException.class, this::reserve);
        assertRolledBack();
    }

    private void assertRolledBack() {
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM daily_train_seat WHERE sell<>'000000'", Integer.class));
        assertEquals(5, jdbc.queryForObject("SELECT MIN(edz) FROM daily_train_ticket WHERE id<>1004", Integer.class));
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM ticket_outbox", Integer.class));
        verify(outbox, never()).wakeAfterCommit();
    }

    @Test void batchKeepsTravelDatesAndRollsBackMissingIntervals() throws Exception {
        prepare(6, 2);
        var second = new ConfirmOrder();
        second.setId(2L);
        var orders = List.of(new BatchSeatReservationService.AutomaticOrder(order, tickets.get(0)),
                new BatchSeatReservationService.AutomaticOrder(second, tickets.get(1)));
        for (var ticket : tickets) { ticket.setSeatTypeCode("2"); }
        jdbc.update("UPDATE confirm_order SET status='I'");
        jdbc.update("INSERT INTO confirm_order(id,status) VALUES(2,'I')");
        var batch = new BatchSeatReservationService(jdbc, tx, seatMapper, outbox);
        jdbc.update("DELETE FROM daily_train_ticket WHERE id=1004");
        assertFalse(batch.reserve(orders));
        assertRolledBack();
        assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM confirm_order WHERE status='I'", Integer.class));
        jdbc.update("INSERT INTO daily_train_ticket(id,date,train_code,start_index,end_index,edz) VALUES(1004,?,'T1',1,4,5)",
                order.getDate());
        assertTrue(batch.reserve(orders));
        assertEquals(3, jdbc.queryForObject("SELECT MIN(edz) FROM daily_train_ticket", Integer.class));
        assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM ticket_outbox", Integer.class));
        for (var payload : jdbc.queryForList("SELECT payload FROM ticket_outbox", String.class)) {
            var ticket = JSON.parseObject(payload, MemberTicketBatchReq.class).getTickets().get(0);
            assertEquals(order.getDate().getTime(), ticket.getTrainDate().getTime());
            assertEquals(Date.valueOf("2031-01-02").getTime(), ticket.getDepartureDate().getTime());
            assertEquals(Date.valueOf("2031-01-03").getTime(), ticket.getArrivalDate().getTime());
        }
        verify(outbox).wakeAfterCommit();
    }
}
