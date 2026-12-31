package com.wei.xin12306.business.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.business.controller.BookingApi;
import com.wei.xin12306.business.feign.MemberFeign;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import com.wei.xin12306.business.req.ConfirmOrderDoReq;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.business.service.BookingIntentService.*;
import com.wei.xin12306.business.service.QueuedAdmissionService.Command;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.interceptor.MemberInterceptor;
import com.wei.xin12306.common.req.MemberTicketBatchReq;
import com.wei.xin12306.common.req.MemberTicketReq;
import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.resp.MemberLoginResp;
import com.wei.xin12306.common.util.JwtUtil;
import org.apache.rocketmq.client.producer.SendCallback;
import org.apache.rocketmq.client.producer.SendResult;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.h2.jdbcx.JdbcDataSource;
import org.junit.jupiter.api.*;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.core.io.ClassPathResource;
import org.springframework.core.io.FileSystemResource;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;
import org.springframework.data.redis.core.script.RedisScript;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowCallbackHandler;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.init.ResourceDatabasePopulator;
import org.springframework.messaging.Message;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.Clock;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;
import static org.springframework.test.util.ReflectionTestUtils.getField;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** 使用真实业务迁移、JDBC 事务、MyBatis 订单映射和队列消费者；外部服务严格隔离。 */
class BookingIntentServiceTest {
    private static final String OP = "booking_A", LOGIN = "member-token", BRIDGE = "test-bridge-secret-32-characters-only";
    private final ObjectMapper json = new ObjectMapper();
    private final MemberFeign member = mock(MemberFeign.class);
    private final StringRedisTemplate redis = mock(StringRedisTemplate.class);
    private final RailAvailabilityService rail = mock(RailAvailabilityService.class);
    private final SkTokenService quota = mock(SkTokenService.class);
    private final List<Command> messages = new ArrayList<>();
    private final List<SendCallback> callbacks = new ArrayList<>();
    private final ObjectProvider<QueuedAdmissionService> queue = mock(ObjectProvider.class);
    private JdbcTemplate jdbc;
    private DataSourceTransactionManager tx;
    private BeforeConfirmOrderService ordinary;
    private ConfirmOrderService orders;
    private final SeatWorkDispatcher seats = mock(SeatWorkDispatcher.class);
    private BookingIntentService service;
    private QueuedAdmissionBatchService batch;

    @BeforeEach
    void start() throws Exception {
        JdbcDataSource ds = new JdbcDataSource();
        ds.setURL("jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1");
        new ResourceDatabasePopulator(new FileSystemResource("../sql/migrations/20261226-business-booking-operation.sql"))
                .execute(ds);
        tx = new DataSourceTransactionManager(ds);
        jdbc = new JdbcTemplate(ds) {
            @Override public void query(String sql, RowCallbackHandler consumer, Object... args) {
                // H2 2.1 解析派生表时不能推断绑定参数类型；只给测试库补类型，不改生产 MySQL 的查询计划。
                String typed = sql.replace("SELECT ? request_id,? ticket_id,? ride_date,? code,? origin,? destination",
                        "SELECT CAST(? AS VARCHAR) request_id,CAST(? AS BIGINT) ticket_id,CAST(? AS DATE) ride_date,"
                                + "CAST(? AS VARCHAR) code,CAST(? AS VARCHAR) origin,CAST(? AS VARCHAR) destination");
                super.query(typed, consumer, args);
            }
        };
        jdbc.execute("CREATE TABLE daily_train_ticket(id BIGINT PRIMARY KEY,date DATE,train_code VARCHAR, `start` VARCHAR,"
                + "`end` VARCHAR,start_index INT,end_index INT,ydz INT,edz INT,rw INT,yw INT,yz INT,update_time DATETIME)");
        jdbc.update("INSERT INTO daily_train_ticket(id,date,train_code,`start`,`end`,start_index,end_index)"
                + " VALUES(11,?,'D11','杭州东','上海虹桥',1,2)", TimetableTime.date(LocalDate.parse("2099-03-21")));
        jdbc.execute("CREATE TABLE order_acceptance(order_id BIGINT PRIMARY KEY,member_id BIGINT,request_key VARCHAR,"
                + "payload VARCHAR,UNIQUE(member_id,request_key))");
        jdbc.execute("CREATE TABLE confirm_order(id BIGINT PRIMARY KEY,member_id BIGINT,date DATE,train_code VARCHAR,"
                + "`start` VARCHAR,`end` VARCHAR,daily_train_ticket_id BIGINT,status CHAR,tickets VARCHAR,"
                + "admission_shares VARCHAR,create_time DATETIME,update_time DATETIME)");
        jdbc.execute("CREATE TABLE queued_order_request(request_id VARCHAR PRIMARY KEY,member_id BIGINT,"
                + "status VARCHAR,order_id BIGINT,message VARCHAR,completed_at DATETIME)");
        jdbc.execute("CREATE TABLE ticket_outbox(order_id BIGINT PRIMARY KEY,delivery_state VARCHAR)");
        var mapper = new SqlSessionFactoryBean();
        mapper.setDataSource(ds);
        mapper.setMapperLocations(new ClassPathResource("mapper/ConfirmOrderMapper.xml"));
        var orderMapper = new SqlSessionTemplate(mapper.getObject()).getMapper(ConfirmOrderMapper.class);
        when(member.myPassengers(LOGIN)).thenReturn(new CommonResp<>(List.of(
                new MemberFeign.OwnedPassenger("909", "1", "张甲", "1"),
                new MemberFeign.OwnedPassenger("808", "2", "林乙", "1"))));
        when(member.validatePassengers(any())).thenReturn(new CommonResp<>());
        when(member.validatePassengersBatch(anyList())).thenAnswer(inv ->
                new CommonResp<>(((List<?>) inv.getArgument(0)).stream().map(o -> true).toList()));
        when(rail.check(any())).thenReturn(fact(7300));
        when(redis.opsForValue()).thenReturn(mock(ValueOperations.class));
        when(redis.execute(any(RedisScript.class), anyList(), any())).thenReturn(1L);
        when(redis.execute(any(RedisScript.class), anyList(), any(), any(), any(), any(), any())).thenReturn(1L);
        when(quota.reservePreferred(any(), anyString(), anyString(), eq(1))).thenReturn("{\"0\":1}");
        when(quota.reservePreferredBatch(any(), anyString(), anyMap())).thenReturn(true);
        // 保留一个同步事务位置，以便验证借用、超时和归还；同行确认仍走独立入口。
        ordinary = new BeforeConfirmOrderService(tx, 2, 1, () -> 0L);
        setField(ordinary, "seats", seats);
        setField(ordinary, "wakeSeats", true);
        orders = new ConfirmOrderService();
        for (Object source : List.of(orders, ordinary)) {
            setField(source, "confirmOrderMapper", orderMapper);
            setField(source, "skTokenService", quota);
            setField(source, "jdbc", jdbc);
        }
        setField(ordinary, "member", member);
        setField(ordinary, "redis", redis);
        setField(ordinary, "bookings", new BookingReceipt(new BookingLedger(jdbc, json, tx), rail));
        batch = new QueuedAdmissionBatchService(jdbc, member, ordinary, quota, tx, 8, 4);
        service = service(true);
        var user = new MemberLoginResp();
        user.setId(1L);
        LoginMemberContext.setMember(user);
    }

    private BookingIntentService service(boolean enabled) {
        var ledger = new BookingLedger(jdbc, json, tx);
        return new BookingIntentService(ledger, new BookingReceipt(ledger, rail), member, redis, ordinary, queue, orders, enabled);
    }

    private List<RailAvailabilityService.Result> fact(long price) {
        return List.of(new RailAvailabilityService.Result("FEASIBLE_AT_CHECK", "SNAPSHOT_ONLY", null, null,
                List.of(new RailAvailabilityService.Fact("11", "2099-03-21", "D11", "杭州东", "上海虹桥", 1, 2,
                        "2099-03-22T01:00+08:00", "2099-03-22T02:10+08:00", "2", 8, price))));
    }

    private void queued() {
        // Broker 只采集序列化后的对象；测试能明确决定回执和消费谁先到。
        var mq = mock(RocketMQTemplate.class);
        doAnswer(inv -> {
            Message<?> message = inv.getArgument(1);
            String body = (String) message.getPayload();
            assertFalse(body.contains("bcf_"));
            assertFalse(body.contains("orders:intent:"));
            messages.add(json.readValue(body, Command.class));
            callbacks.add(inv.getArgument(3));
            return null;
        }).when(mq).asyncSendOrderly(anyString(), any(Message.class), anyString(), any(SendCallback.class), anyLong());
        QueuedAdmissionService publisher = new QueuedAdmissionService(8);
        setField(publisher, "redis", redis);
        setField(publisher, "mq", mq);
        setField(publisher, "mapper", json);
        setField(publisher, "topic", "test");
        setField(publisher, "permitTimeoutMillis", 15000L);
        when(queue.getIfAvailable()).thenReturn(publisher);
    }

    private void acknowledge(int index) {
        SendResult ack = new SendResult();
        ack.setSendStatus(SendStatus.SEND_OK);
        callbacks.get(index).onSuccess(ack);
    }

    @AfterEach void stop() {
        LoginMemberContext.remove();
        if (jdbc != null) { jdbc.execute("SET DB_CLOSE_DELAY 0"); }
    }

    private Long purchase(String key) {
        var req = new ConfirmOrderDoReq();
        req.setImageCodeToken(key);
        req.setImageCode("test");
        req.setDailyTrainTicketId(11L);
        req.setTrainCode("D11");
        req.setDate(TimetableTime.date(LocalDate.parse("2099-03-21")));
        req.setStart("杭州东");
        req.setEnd("上海虹桥");
        var ticket = new ConfirmOrderTicketReq();
        ticket.setPassengerId(909L);
        ticket.setPassengerName("张甲");
        ticket.setSeatTypeCode("2");
        req.setTickets(List.of(ticket));
        return ordinary.beforeDoConfirm(req);
    }

    @Test void ordinarySlotCoversOnlyTheTransactionAndSurvivesRollback() {
        var slots = (Semaphore) getField(ordinary, "ordinarySlots");
        when(member.validatePassengers(any())).thenAnswer(call -> {
            assertEquals(1, slots.availablePermits(), "远程乘客校验不占用数据库名额");
            return new CommonResp<>();
        });
        when(quota.reservePreferred(any(), anyString(), anyString(), eq(1))).thenAnswer(call -> {
            assertEquals(0, slots.availablePermits());
            throw new IllegalStateException("模拟额度写入失败");
        }).thenReturn("{\"0\":1}");
        assertThrows(IllegalStateException.class, () -> purchase("rollback"));
        assertEquals(0, count("order_acceptance"));
        verifyNoInteractions(seats);
        assertNotNull(purchase("after-rollback"));
        assertEquals(1, count("confirm_order"));
        assertEquals(1, slots.availablePermits());
        verify(seats).wake(any());
    }

    @Test void burstEndsAtTheWindowBoundaryEvenIfEarlierTransactionsAreStillRunning() {
        // 两条连接，前八笔不触发，第九笔仍在同一个 20 ms 窗口内才识别为突发。
        var clock = new java.util.concurrent.atomic.AtomicLong();
        var window = new BeforeConfirmOrderService.ArrivalWindow(2, clock::get);
        for (int i = 0; i < 8; i++) { assertFalse(window.record()); }
        clock.set(TimeUnit.MILLISECONDS.toNanos(20) - 1);
        assertTrue(window.record());
        clock.incrementAndGet();
        assertFalse(window.record());
        clock.addAndGet(TimeUnit.SECONDS.toNanos(1));
        assertFalse(window.record());
    }

    @Test void saturatedOrdinaryAdmissionFallsBackWithoutReleasingAnotherRequestsSlot() {
        var slots = (Semaphore) getField(ordinary, "ordinarySlots");
        var window = (BeforeConfirmOrderService.ArrivalWindow) getField(ordinary, "arrivals");
        for (int i = 0; i < 8; i++) { window.record(); }
        assertTrue(slots.tryAcquire());
        try {
            // 模拟唯一名额仍由另一笔持有。超时只取消本机限并发，原订单仍需完整验码、扣款和提交。
            assertNotNull(purchase("busy"));
            assertEquals(0, slots.availablePermits());
            assertEquals(1, count("confirm_order"));
            verify(redis).execute(any(RedisScript.class), eq(List.of("busy")), eq("test"));
            verify(quota).reservePreferred(any(), eq("D11"), anyString(), eq(1));
        } finally {
            slots.release();
        }
    }

    @Test void interruptedWaitPreservesInterruptAndDoesNotConsumeTheChallenge() {
        var slots = (Semaphore) getField(ordinary, "ordinarySlots");
        when(member.validatePassengers(any())).thenAnswer(call -> {
            // 归属核验返回时取消本次请求，等待线程尚未借用数据库连接。
            Thread.currentThread().interrupt();
            return new CommonResp<>();
        });
        try {
            var failure = assertThrows(IllegalStateException.class, () -> purchase("interrupted"));
            assertInstanceOf(InterruptedException.class, failure.getCause());
            assertTrue(Thread.currentThread().isInterrupted());
        } finally {
            Thread.interrupted();
        }
        assertEquals(1, slots.availablePermits());
        assertEquals(0, count("order_acceptance"));
        verifyNoInteractions(quota, redis, seats);
    }

    @Test void queueCountsEarlierOrdersAcrossOwnersButOnlyOnTheSameRun() {
        // 与本人同毫秒的低 ID 不排在前面。另一会员可以在队列中，但不能直接读取其订单。
        jdbc.update("""
                INSERT INTO confirm_order(id,member_id,date,train_code,status,create_time) VALUES
                (1,2,'2099-03-21','D11','I','2099-01-01 11:00:00.001'),
                (2,2,'2099-03-21','D11','P','2099-01-01 11:00:00.002'),
                (3,1,'2099-03-21','D11','W','2099-01-01 11:00:00.003'),
                (4,1,'2099-03-22','D11','I','2099-01-01 11:00:00.004'),
                (5,1,'2099-03-21','D12','I','2099-01-01 11:00:00.005'),
                (6,1,'2099-03-21','D11','I','2099-01-01 11:00:00.006'),
                (7,1,'2099-03-21','D11','I','2099-01-01 11:00:00.006'),
                (8,1,'2099-03-21','D11','I','2099-01-01 11:00:00.007')
                """);
        assertEquals(2, orders.queryLineCount(7L));
        assertEquals(4, orders.queryLineCount(8L));
        assertEquals(0, orders.queryLineCount(4L));
        for (long id : new long[]{1, 99}) {
            var error = assertThrows(IllegalArgumentException.class, () -> orders.queryLineCount(id));
            assertEquals("订单不存在", error.getMessage());
        }
        // 取消后其他会员的实时计数也必须变化，不能使用过期的排名。
        assertEquals(1, orders.cancel(6L));
        assertEquals(3, orders.queryLineCount(8L));
        assertEquals(-4, orders.queryLineCount(6L));
    }

    @Test void queueTerminalCodesNeedNoTimestampButInitMustHaveOne() {
        jdbc.update("INSERT INTO confirm_order(id,member_id,date,train_code,status) VALUES(1,1,'2099-03-21','D11','I')");
        assertThrows(RuntimeException.class, () -> orders.queryLineCount(1L));
        // P 与 W 都表示已开始处理，不再计算排在前面的人数。
        java.util.Map.of("P", 0, "W", 0, "S", -1, "F", -2, "E", -3, "C", -4).forEach((status, expected) -> {
            jdbc.update("UPDATE confirm_order SET status=? WHERE id=1", status);
            assertEquals(expected, orders.queryLineCount(1L));
        });
    }

    private Prepare input(String operation, String slot, String passenger) {
        return new Prepare(operation, slot, "11", "2099-03-21", "D11", "杭州东", "上海虹桥", "2", 7300, List.of(passenger));
    }

    private Status open(String op) {
        return service.prepare(1, LOGIN, input(op, "slot_" + op, "909"));
    }

    private Submission confirm(Status intent) {
        var signed = service.confirm(1, intent.intentId(), new Consent(intent.operationId(), intent.version(), "captcha1234", "ABCD"));
        return new Submission(signed.operationId(), signed.version(), signed.confirmationRef());
    }

    private Status submit(String op) {
        var intent = open(op);
        return service.submit(1, LOGIN, intent.intentId(), confirm(intent));
    }

    @Test void prepareReplaysWithoutWritingOrdersAndCannotSwitchOwnersOrSlots() {
        Status first = open(OP);
        assertEquals("AWAITING_CONFIRMATION", first.businessState());
        assertEquals("2099-03-21", first.runDate());
        assertTrue(first.departureDateTime().startsWith("2099-03-22"));
        assertEquals(List.of("张甲"), service.review(1, LOGIN, first.intentId(), OP).passengerNames());
        assertEquals(first, open(OP));
        assertThrows(BookingLedger.Missing.class, () -> service.status(2, OP));
        assertThrows(IllegalArgumentException.class, () -> service.prepare(1, LOGIN, input(OP, "different_slot", "909")));
        assertThrows(IllegalArgumentException.class, () -> service.prepare(1, LOGIN, input("new_booking", first.slotId(), "909")));
        assertThrows(IllegalArgumentException.class, () -> service.prepare(1, LOGIN, input("booking_C", "next_slot", "808")));
        assertEquals(0, count("confirm_order"));
        verifyNoInteractions(quota);
    }

    @Test void challengeReissueAndChangedFareCannotUseAnOldApproval() {
        Status first = open(OP);
        Submission stale = confirm(first);
        Submission valid = confirm(service.status(1, OP));
        assertThrows(IllegalArgumentException.class, () -> service.submit(1, LOGIN, first.intentId(), stale));
        when(rail.check(any())).thenReturn(fact(7301));
        assertThrows(IllegalArgumentException.class, () -> service.submit(1, LOGIN, first.intentId(), valid));
        when(rail.check(any())).thenReturn(fact(7300));
        jdbc.update("UPDATE booking_operation SET proof_until=0");
        assertThrows(IllegalArgumentException.class, () -> service.submit(1, LOGIN, first.intentId(), valid));
        assertEquals("AWAITING_CONFIRMATION", service.status(1, OP).businessState());
        assertEquals(0, count("order_acceptance"));
    }

    @Test void repeatedConcurrentSubmitCreatesOneOrderAndStatusSurvivesRestart() throws Exception {
        Status first = open(OP);
        Submission proof = confirm(first);
        var pool = Executors.newFixedThreadPool(5);
        CountDownLatch signal = new CountDownLatch(1);
        try {
            var tasks = java.util.stream.IntStream.range(0, 5).mapToObj(i -> pool.submit(() -> {
                signal.await();
                return service.submit(1, LOGIN, first.intentId(), proof);
            })).toList();
            signal.countDown();
            for (var future : tasks) { assertEquals(OP, future.get(4, TimeUnit.SECONDS).operationId()); }
        } finally {
            pool.shutdownNow();
        }
        assertEquals(1, count("order_acceptance"));
        assertEquals(1, count("confirm_order"));
        verify(quota, times(1)).reservePreferred(any(), eq("D11"), anyString(), eq(1));
        verify(seats).wake(any());
        var restarted = service(false);
        var accepted = restarted.status(1, OP);
        assertEquals("ORDINARY", accepted.mode());
        assertEquals("WAITING", accepted.businessState());
        assertTrue(accepted.cancelEligible());
        long version = accepted.version();
        for (String next : List.of("P", "W", "S")) {
            jdbc.update("UPDATE confirm_order SET status=?", next);
            Status state = restarted.status(1, OP);
            assertTrue(state.version() > version);
            version = state.version();
        }
        var replay = restarted.submit(1, LOGIN, first.intentId(), proof);
        assertEquals("ISSUED", replay.businessState());
        assertTrue(replay.orderTerminal());
        assertFalse(replay.safeToRebook());
        assertEquals(accepted.orderId(), replay.orderId());
    }

    @Test void queuedBatchBindsEachOperationByRequestAndNotByDeliveryPosition() {
        queued();
        var left = submit(OP);
        var right = submit("booking_B");
        assertEquals("RECONCILING", left.businessState());
        assertEquals("QUEUED", left.mode());
        acknowledge(1);
        assertEquals("QUEUED", service.status(1, right.operationId()).businessState());
        batch.accept(List.of(messages.get(1), messages.get(0)));
        acknowledge(0);
        batch.accept(List.copyOf(messages));
        for (var original : List.of(left, right)) {
            var after = service.status(1, original.operationId());
            assertEquals("WAITING", after.businessState());
            assertEquals(jdbc.queryForObject("SELECT order_id FROM queued_order_request WHERE request_id=?",
                    String.class, original.requestId()), after.orderId());
        }
        assertEquals(2, count("confirm_order"));
        assertEquals(2, count("order_acceptance"));
        // 同车合批只通知一次，已经落库的重放不再次通知。
        verify(seats).wake(argThat(dto -> "D11".equals(dto.getTrainCode())));
    }

    @Test void queuedFallbackConsumesOnceAndRejectsUntrustedPayloadsAtomically() {
        queued();
        var first = submit(OP);
        var command = messages.get(0);
        var item = command.order().getTickets().get(0);
        item.setPassengerName("篡改内容");
        assertThrows(IllegalStateException.class, () -> ordinary.acceptQueued(command.order(), 1,
                command.requestId(), command.operationId()));
        assertEquals(0, count("confirm_order"));
        assertEquals(0, count("order_acceptance"));
        verifyNoInteractions(seats);
        item.setPassengerName("张甲");
        when(quota.reservePreferredBatch(any(), anyString(), anyMap())).thenReturn(false);
        batch.accept(messages);
        assertEquals(1, count("confirm_order"));
        assertEquals("WAITING", service.status(1, first.operationId()).businessState());
        verify(seats).wake(any());
    }

    @Test void queuedPriceChangeWritesARejectionBeforeCharging() {
        queued();
        var original = submit(OP);
        when(rail.check(any())).thenReturn(fact(7301));
        batch.accept(messages);
        acknowledge(0);
        var rejected = service.status(1, OP);
        assertEquals("REJECTED", rejected.businessState());
        assertTrue(rejected.operationTerminal());
        assertTrue(rejected.safeToRebook());
        assertEquals("REJECTED", jdbc.queryForObject("SELECT status FROM queued_order_request WHERE request_id=?",
                String.class, original.requestId()));
        assertEquals(0, count("confirm_order"));
        verifyNoInteractions(quota, seats);
    }

    @Test void localWakeupRunsAfterCommitAndCannotRejectAnAcceptedOrder() {
        // 另取独立连接读取：不能依赖提交线程尚未解绑的事务连接。
        doAnswer(call -> {
            try (var connection = jdbc.getDataSource().getConnection();
                 var query = connection.createStatement();
                 var rs = query.executeQuery("SELECT COUNT(*) FROM confirm_order WHERE status='I'")) {
                assertTrue(rs.next());
                assertEquals(1, rs.getInt(1));
            }
            throw new IllegalStateException("模拟本地调度失败");
        }).when(seats).wake(any());
        assertEquals("WAITING", submit(OP).businessState());
        verify(seats).wake(any());
        assertEquals(1, count("order_acceptance"));
    }

    @Test void rollbackOrDisabledWakeupLeavesRecoveryToTheScanner() {
        new TransactionTemplate(tx).executeWithoutResult(status -> {
            ordinary.wakeAfterCommit(new java.util.Date(), "D11");
            verifyNoInteractions(seats);
            status.setRollbackOnly();
        });
        setField(ordinary, "wakeSeats", false);
        assertEquals("WAITING", submit(OP).businessState());
        verifyNoInteractions(seats);
    }

    @Test void expiredConfirmationCannotReopenAReleasedSlotOrReuseAChallenge() {
        var original = open(OP);
        when(redis.execute(any(RedisScript.class), anyList(), eq("FAIL"))).thenReturn(0L);
        assertThrows(IllegalArgumentException.class, () -> service.confirm(1, original.intentId(),
                new Consent(OP, 1L, "old-captcha", "FAIL")));
        var proof = confirm(original);
        jdbc.update("UPDATE booking_operation SET expires_at=0");
        assertTrue(service.status(1, OP).safeToRebook());
        var replacement = service.prepare(1, LOGIN, input("reopened", original.slotId(), "909"));
        assertNotEquals(original.intentId(), replacement.intentId());
        assertEquals("EXPIRED", service.submit(1, LOGIN, original.intentId(), proof).businessState());
        assertThrows(IllegalArgumentException.class, () ->
                BeforeConfirmOrderService.validateCaptchaToken("orders:intent:protected"));
        assertEquals(0, count("order_acceptance"));
    }

    @Test void interruptedOrdinarySubmissionKeepsSlotWhenTheOutcomeIsUnknown() {
        var reserved = open(OP);
        var proof = confirm(reserved);
        when(member.validatePassengers(any())).thenThrow(new IllegalStateException("network interrupted"));
        assertThrows(IllegalStateException.class, () -> service.submit(1, LOGIN, reserved.intentId(), proof));
        var retry = service(false).submit(1, LOGIN, reserved.intentId(), proof);
        assertEquals("RECONCILING", retry.businessState());
        assertFalse(retry.safeToRebook());
        assertThrows(IllegalArgumentException.class, () ->
                service.prepare(1, LOGIN, input("next_attempt", reserved.slotId(), "909")));
        verify(member, times(1)).validatePassengers(any());
        assertEquals(0, count("confirm_order"));
    }

    private BookingLedger expiryReader(Status intent) {
        return new BookingLedger(jdbc, json, tx, Clock.fixed(Instant.parse(intent.expiresAt()), ZoneOffset.UTC));
    }

    @Test void stalePreparedReadCannotExpireAnOrderAlreadySubmittedAtTheBoundary() {
        var intent = open(OP);
        var proof = confirm(intent);
        // 模拟 T17 已取走旧快照，随后 T16 先提交；T17 计算结果时恰好到达截止线。
        var reader = expiryReader(intent);
        var snapshot = reader.load(1, OP);
        var submitted = service.submit(1, LOGIN, intent.intentId(), proof);
        jdbc.update("UPDATE confirm_order SET status='S'");
        var result = reader.status(snapshot);
        assertEquals("ISSUED", result.businessState());
        assertEquals(submitted.orderId(), result.orderId());
        assertFalse(result.safeToRebook());
    }

    @Test void staleReadCannotCloseQueuedAdmissionOrPendingCancellation() {
        queued();
        var buy = open(OP);
        var reader = expiryReader(buy);
        var snapshot = reader.load(1, OP);
        service.submit(1, LOGIN, buy.intentId(), confirm(buy));
        assertEquals("RECONCILING", reader.status(snapshot).businessState());
        assertFalse(reader.status(snapshot).safeToRebook());
        batch.accept(messages);
        var cancel = service.prepareCancel(1, new Cancel("cancel_D", service.status(1, OP).orderId()));
        var cancelProof = confirm(cancel);
        var oldCancel = reader.load(1, cancel.operationId());
        var result = service.cancel(1, cancel.intentId(), cancelProof);
        assertEquals(result, expiryReader(cancel).status(oldCancel));
    }

    @Test void depletedAdmissionBudgetIsNotEvidenceThatSeatsSoldOut() {
        // 报价仍有座位，但两级准入额度均告罄。只能报告准入不可用，不能伪造席位终态。
        when(quota.reservePreferred(any(), anyString(), anyString(), eq(1))).thenReturn(null);
        when(quota.reserveFromAvailableShards(any(), anyString(), eq(1))).thenReturn(null);
        var result = submit(OP);
        assertEquals("ADMISSION_BUSY", result.businessState());
        assertNull(result.orderId());
        assertTrue(result.safeToRebook());
        assertEquals(0, count("order_acceptance"));
    }

    @Test void failedOrderWithPendingDeliveryNeedsReviewUntilCompensated() {
        var accepted = submit(OP);
        jdbc.update("UPDATE confirm_order SET status='F'");
        jdbc.update("INSERT INTO ticket_outbox VALUES(?,'PENDING')", accepted.orderId());
        var unresolved = service.status(1, OP);
        assertFalse(unresolved.operationTerminal());
        assertFalse(unresolved.orderTerminal());
        assertFalse(unresolved.safeToRebook());
        jdbc.update("UPDATE ticket_outbox SET delivery_state='COMPENSATED'");
        var closed = service.status(1, OP);
        assertEquals("FAILED", closed.businessState());
        assertTrue(closed.operationTerminal());
        assertTrue(closed.safeToRebook());
        assertTrue(closed.version() > unresolved.version());
    }

    @Test void queueTimeoutNeverResubmitsOrInfersFailureFromAnEmptyReceipt() {
        queued();
        var intent = open(OP);
        var proof = confirm(intent);
        var first = service.submit(1, LOGIN, intent.intentId(), proof);
        callbacks.get(0).onException(new RuntimeException("transport failure"));
        when(queue.getIfAvailable()).thenReturn(null);
        var restarted = service(false);
        assertEquals("RECONCILING", restarted.submit(1, LOGIN, intent.intentId(), proof).businessState());
        assertEquals(1, messages.size());
        assertThrows(IllegalArgumentException.class, () -> service.prepare(1, LOGIN,
                input("different", first.slotId(), "909")));
        jdbc.update("INSERT INTO queued_order_request(request_id,member_id,status,completed_at) VALUES(?,1,'REJECTED',NOW())",
                first.requestId());
        assertTrue(restarted.status(1, OP).safeToRebook());
        batch.accept(messages);
        assertEquals(0, count("confirm_order"));
    }

    @Test void cancellationNeedsIndependentConfirmationAndRefundsOnlyOnce() {
        var order = submit(OP);
        Cancel req = new Cancel("cancel_A", order.orderId());
        var cancel = service.prepareCancel(1, req);
        assertEquals(order.slotId(), cancel.slotId());
        assertEquals(cancel, service.prepareCancel(1, req));
        assertThrows(IllegalArgumentException.class, () -> service.cancel(1, cancel.intentId(),
                new Submission(cancel.operationId(), cancel.version(), "bcf_" + "x".repeat(43))));
        var proof = confirm(cancel);
        var result = service.cancel(1, cancel.intentId(), proof);
        assertEquals("CANCELED", result.businessState());
        assertEquals(result, service.cancel(1, cancel.intentId(), proof));
        verify(quota, times(1)).refund(Long.parseLong(order.orderId()));
        assertTrue(service.status(1, OP).safeToRebook());
        assertNotEquals(order.intentId(), service.prepare(1, LOGIN,
                input("another_order", order.slotId(), "909")).intentId());
    }

    @Test void issuanceWinsOverPreviouslyConfirmedCancellation() {
        var order = submit(OP);
        var cancel = service.prepareCancel(1, new Cancel("cancel_B", order.orderId()));
        var proof = confirm(cancel);
        jdbc.update("UPDATE confirm_order SET status='S'");
        var result = service.cancel(1, cancel.intentId(), proof);
        assertEquals("CANCEL_DENIED", result.businessState());
        assertEquals("ISSUED", result.orderState());
        verify(quota, never()).refund(anyLong());
    }

    @Test void bridgeIsRequiredAndConfirmationMaterialIsNotReturnedByTheStatusApi() throws Exception {
        JwtUtil.configure("isolated-test-member-key-32-characters");
        var login = JwtUtil.createToken(1L, "fake");
        var http = MockMvcBuilders.standaloneSetup(new BookingApi(service, BRIDGE))
                .addInterceptors(new MemberInterceptor()).build();
        String url = "/internal/ticketing/intents";
        var req = input(OP, "slot_" + OP, "909");
        http.perform(post(url).header("X-Ticketing-Key", BRIDGE)
                .contentType(MediaType.APPLICATION_JSON).content(json.writeValueAsBytes(req)))
                .andExpect(status().isUnauthorized());
        http.perform(post(url).header("token", login).contentType(MediaType.APPLICATION_JSON).content(json.writeValueAsBytes(req)))
                .andExpect(status().isForbidden());
        var first = open(OP);
        confirm(first);
        http.perform(get("/internal/ticketing/operations/" + OP).header("token", JwtUtil.createToken(2L, "other"))
                .header("X-Ticketing-Key", BRIDGE)).andExpect(status().isNotFound());
        var result = http.perform(get("/internal/ticketing/operations/" + OP).header("token", login)
                        .header("X-Ticketing-Key", BRIDGE))
                .andExpect(status().isOk()).andExpect(header().string("Cache-Control", "no-store"))
                .andExpect(jsonPath("$.content.businessState").value("CONFIRMED")).andReturn();
        String body = result.getResponse().getContentAsString();
        assertFalse(body.contains("confirmationRef"));
        assertFalse(body.contains("passengerIds"));
        assertFalse(body.contains("imageCode"));
    }

    @Test void compensationRestoresHardSeatsBeforeReleasingAFailedSlot() {
        var order = submit(OP);
        jdbc.update("UPDATE confirm_order SET status='W'");
        jdbc.execute("CREATE TABLE daily_train_seat(id BIGINT PRIMARY KEY,date DATE,train_code VARCHAR,"
                + "carriage_index INT,`row` VARCHAR,col VARCHAR,seat_type VARCHAR,sell VARCHAR,update_time DATETIME)");
        jdbc.update("INSERT INTO daily_train_seat VALUES(1,?,'D11',1,'01','A','5','010',NOW())",
                TimetableTime.date(LocalDate.parse("2099-03-21")));
        jdbc.update("INSERT INTO ticket_outbox VALUES(?,'PENDING')", order.orderId());
        TicketCompensationService compensation = new TicketCompensationService();
        setField(compensation, "jdbc", jdbc);
        setField(compensation, "skTokenService", quota);
        var batch = new MemberTicketBatchReq();
        batch.setOrderId(Long.valueOf(order.orderId()));
        var ticket = new MemberTicketReq();
        ticket.setCarriageIndex(1);
        ticket.setSeatRow("01");
        ticket.setSeatCol("A");
        ticket.setSeatType("5");
        batch.setTickets(List.of(ticket));
        new TransactionTemplate(tx).executeWithoutResult(ignore -> compensation.compensate(batch));
        assertEquals(1, jdbc.queryForObject("SELECT yz FROM daily_train_ticket", Integer.class));
        assertEquals("FAILED", service.status(1, OP).businessState());
        assertTrue(service.status(1, OP).safeToRebook());
    }

    private int count(String table) {
        return jdbc.queryForObject("SELECT COUNT(*) FROM " + table, Integer.class);
    }
}
