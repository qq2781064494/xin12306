package com.wei.xin12306.business.service;

import com.wei.xin12306.business.controller.RailAvailabilityController;
import com.wei.xin12306.business.controller.MemberOrderReadApi;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.MemberLoginResp;
import com.wei.xin12306.business.service.journey.JourneyRepository;
import org.junit.jupiter.api.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.time.*;
import java.util.*;

import static com.wei.xin12306.business.service.RailAvailabilityService.*;
import static com.wei.xin12306.business.service.SeatCapacityCheck.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** 只使用内存 H2 的模拟区间、实际 JourneyRepository 和正式 SQL，绝不读取用户数据库。 */
class RailAvailabilityTest {
    private final SingleConnectionDataSource data = new SingleConnectionDataSource(
            "jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL", "sa", "", true);
    private final JdbcTemplate jdbc = new JdbcTemplate(data);
    private final RailAvailabilityService service = new RailAvailabilityService(jdbc, new JourneyRepository(jdbc),
            new TimetableBatchService(jdbc, null, null, true, 3, "0 10 0 * * *"),
            Clock.fixed(Instant.parse("2031-03-21T02:00:00Z"), TimetableTime.ZONE));

    @BeforeEach void setup() {
        jdbc.execute("CREATE TABLE train(code varchar(10))");
        jdbc.execute("CREATE TABLE train_station(train_code varchar(10), `index` int, name varchar(20))");
        jdbc.execute("CREATE TABLE daily_train(`date` date,code varchar(10),type varchar(1))");
        jdbc.execute("CREATE TABLE daily_train_seat(`date` date,train_code varchar(10),seat_type varchar(1),sell varchar(512))");
        jdbc.execute("""
                CREATE TABLE daily_train_ticket(id bigint PRIMARY KEY,`date` date DEFAULT '2031-03-21',
                  train_code varchar(10) DEFAULT 'D1',`start` varchar(20),`end` varchar(20),start_index int,end_index int,
                  start_time time,end_time time,departure_date date DEFAULT '2031-03-22',arrival_date date DEFAULT '2031-03-22',
                  ydz int DEFAULT 1,ydz_price decimal(8,2) DEFAULT 201.50,edz int,edz_price decimal(8,2) DEFAULT 87.32,
                  rw int DEFAULT 0,rw_price decimal(8,2),yw int DEFAULT 0,yw_price decimal(8,2),yz int DEFAULT 0,
                  yz_price decimal(8,2),create_time timestamp DEFAULT '2031-03-20 00:14:00')
                """);
        jdbc.update("INSERT INTO train VALUES('D1')");
        jdbc.update("INSERT INTO train_station VALUES('D1',1,'武昌'),('D1',2,'岳阳'),('D1',3,'长沙')");
        jdbc.update("INSERT INTO daily_train VALUES('2031-03-21','D1','D')");
        jdbc.update("""
                INSERT INTO daily_train_ticket(id,`start`,`end`,start_index,end_index,start_time,end_time,edz)
                VALUES(11,'武昌','岳阳',1,2,'01:00','02:00',2),(12,'岳阳','长沙',2,3,'02:05','03:05',1),
                      (13,'武昌','长沙',1,3,'01:00','03:05',1)
                """);
        jdbc.update("""
                INSERT INTO daily_train_seat VALUES('2031-03-21','D1','2','000'),('2031-03-21','D1','2','001'),
                    ('2031-03-21','D1','1','000')
                """);
    }

    @AfterEach void close() { LoginMemberContext.remove(); data.destroy(); }
    private static Demand leg(int id) { return new Demand(Integer.toString(id), "2", 1); }
    private static Combination group(Demand... legs) { return new Combination(List.of(legs)); }

    @Test void windowsSeparateActualBoardingAndConfiguredRunDays() {
        LocalDate day = LocalDate.of(2031, 3, 22);
        var ready = service.window(new WindowQuery(day, "武昌", "长沙", "D1"));
        assertEquals("READY", ready.status());
        assertEquals("2031-03-23", ready.windowEnd());
        assertEquals("2031-03-22", ready.generatedEnd());
        assertEquals("2031-03-20T00:14+08:00", ready.lastGeneratedAt());
        assertEquals("PENDING_GENERATION", service.window(new WindowQuery(day.minusDays(1), "武昌", "长沙", null)).status());
        assertEquals("NOT_COVERED", service.window(new WindowQuery(day, "长沙", "武昌", null)).status());
        var outside = service.window(new WindowQuery(day.plusDays(3), null, null, null));
        assertEquals("OUTSIDE_WINDOW", outside.status());
        assertEquals("2031-03-23T00:10+08:00", outside.nextCheckAt());
        jdbc.update("DELETE FROM train");
        assertEquals("UNKNOWN", service.window(new WindowQuery(day, "杭州", "长沙", null)).status());
    }

    @Test void alternativesAreIndependentAndASeatCanBeReusedAtTheBoundary() {
        var results = service.check(new Check(List.of(group(leg(13), leg(12)), group(leg(11), leg(12)),
                group(leg(13), new Demand("12", "1", 1)))));
        var conflict = results.get(0);
        assertEquals("INFEASIBLE", conflict.status());
        assertEquals(2, conflict.conflictFrom());
        assertEquals(3, conflict.conflictTo());
        assertEquals("FEASIBLE_AT_CHECK", results.get(1).status());
        assertEquals("FEASIBLE_AT_CHECK", results.get(2).status());
        var priced = results.get(2).facts().get(0);
        assertEquals(8732, priced.unitPriceCents());
        assertEquals("2031-03-21", priced.runDate());
        assertEquals("2031-03-22T01:00+08:00", priced.departureDateTime());
        assertEquals(List.of("000", "001"), jdbc.queryForList(
                "SELECT sell FROM daily_train_seat WHERE seat_type='2' ORDER BY sell", String.class));
        assertEquals(1, jdbc.queryForObject("SELECT edz FROM daily_train_ticket WHERE id=13", Integer.class));
    }

    @Test void missingDataOrInvalidBitsCanNeverBecomePositiveOffers() {
        var request = new Check(List.of(group(leg(13))));
        jdbc.update("UPDATE daily_train_seat SET sell='10x' WHERE seat_type='2'");
        assertEquals("INVALID_BITMAP", service.check(request).get(0).reason());
        jdbc.update("UPDATE daily_train_ticket SET edz_price=NULL WHERE id=13");
        assertEquals("MISSING_OFFER", service.check(request).get(0).reason());
        jdbc.update("UPDATE daily_train_ticket SET departure_date=NULL WHERE id=13");
        assertEquals("UNVERIFIED", service.check(request).get(0).status());
        assertEquals("UNVERIFIED", service.check(new Check(List.of(group(leg(404))))).get(0).status());
    }

    @Test void publicReadEndpointsValidateNestedLimitsAndRejectStanding() throws Exception {
        var mvc = MockMvcBuilders.standaloneSetup(new RailAvailabilityController(service)).build();
        mvc.perform(get("/rail-availability/window?date=2031-03-22&trainCode=D1"))
                .andExpect(status().isOk()).andExpect(jsonPath("$.content.status").value("READY"));
        mvc.perform(get("/rail-availability/window?date=2031-03-22&start=A")).andExpect(status().isBadRequest());
        for (String seat : List.of("WZ", "2")) {
            var action = mvc.perform(post("/rail-availability/check").contentType("application/json").content("""
                    {"combinations":[{"demands":[{"ticketId":"13","seatType":"%s","quantity":1}]}]}
                    """.formatted(seat)));
            if (seat.equals("WZ")) { action.andExpect(status().isBadRequest()); }
            else { action.andExpect(status().isOk()).andExpect(jsonPath("$.content[0].status").value("FEASIBLE_AT_CHECK")); }
        }
    }

    @Test void adjacentAvailabilityAloneDoesNotImplyAContinuousSeat() {
        var verdict = verify(List.of(new Need(1,3,1,1)), Map.of(1,1,2,1), List.of("010","001"));
        assertEquals("NO_CONTINUOUS_SEAT", verdict.reason());
        var collision = verify(List.of(new Need(1,3,1,1), new Need(2,4,1,1)),
                Map.of(1,1,2,2,3,1), List.of("0000","0101"));
        assertEquals("SHARED_SEAT_CONFLICT", collision.reason());
    }

    @Test void seatLayoutReflectsTheSelectedClassAndExistingWebThreshold() throws Exception {
        var first = service.seatOptions(new Demand("13","1",1));
        assertEquals(List.of("A","C","D","F"), first.relativeColumns());
        assertEquals(List.of(1,2), first.relativeRows());
        assertFalse(first.webPreferenceAllowed());
        assertEquals("BELOW_WEB_THRESHOLD", first.reason());
        // 普通页面以 20 张作开关，临界点也可展示相对选座。
        for (int i = 0; i < 19; i++) {
            jdbc.update("INSERT INTO daily_train_seat VALUES('2031-03-21','D1','1','000')");
        }
        jdbc.update("UPDATE daily_train_ticket SET ydz=20");
        assertTrue(service.seatOptions(new Demand("13","1",5)).webPreferenceAllowed());
        jdbc.update("UPDATE daily_train_ticket SET rw=1, rw_price=100");
        jdbc.update("INSERT INTO daily_train_seat VALUES('2031-03-21','D1','3','000')");
        var berth = service.seatOptions(new Demand("13","3",1));
        assertEquals("BERTH_AUTO_ONLY", berth.reason());
        assertTrue(berth.relativeColumns().isEmpty());
        var mvc = MockMvcBuilders.standaloneSetup(new RailAvailabilityController(service)).build();
        mvc.perform(get("/rail-availability/seat-options?ticketId=13&seatType=2&quantity=1"))
                .andExpect(status().isOk()).andExpect(jsonPath("$.content.relativeColumns[1]").value("B"))
                .andExpect(jsonPath("$.content.check.facts[0].seatType").value("2"));
    }

    @Test void orderPageIsBoundToLoginAndFilteredByActualBoardingDay() throws Exception {
        jdbc.execute("""
                CREATE TABLE confirm_order(id bigint PRIMARY KEY,member_id bigint,status char(1),
                  daily_train_ticket_id bigint,`date` date DEFAULT '2031-03-21',train_code varchar(10) DEFAULT 'D1',
                  `start` varchar(20) DEFAULT '武昌',`end` varchar(20) DEFAULT '长沙',
                  create_time timestamp DEFAULT '2031-03-18 08:00:00',tickets varchar(128) DEFAULT 'private-data')
                """);
        jdbc.update("""
                INSERT INTO confirm_order(id,member_id,status,daily_train_ticket_id)
                VALUES(901,101,'I',13),(902,101,'W',13),(903,102,'S',13),(904,101,'E',999)
                """);
        var svc = new MemberOrderReadService(jdbc);
        var mvc = MockMvcBuilders.standaloneSetup(new MemberOrderReadApi(svc)).build();
        var path = "/confirm-order/my-orders?page=1&size=2";
        mvc.perform(get(path)).andExpect(status().isUnauthorized());
        var member = new MemberLoginResp();
        member.setId(101L);
        LoginMemberContext.setMember(member);
        mvc.perform(get(path + "&memberId=102")).andExpect(status().isBadRequest());
        mvc.perform(get(path + "&fromDate=2031-03-23&toDate=2031-03-21")).andExpect(status().isBadRequest());
        mvc.perform(get(path)).andExpect(status().isOk()).andExpect(header().string("Cache-Control","no-store"))
                .andExpect(jsonPath("$.content.total").value(3))
                .andExpect(jsonPath("$.content.list[0].orderId").value("904"))
                .andExpect(jsonPath("$.content.list[0].departureDateTime").doesNotExist())
                .andExpect(jsonPath("$.content.list[1].orderState").value("ISSUING"))
                .andExpect(jsonPath("$.content.list[1].tickets").doesNotExist())
                .andExpect(jsonPath("$.content.list[1].memberId").doesNotExist());
        mvc.perform(get(path + "&fromDate=2031-03-22&toDate=2031-03-22&trainCode=D1&status=WAITING"))
                .andExpect(status().isOk()).andExpect(jsonPath("$.content.total").value(1))
                .andExpect(jsonPath("$.content.list[0].runDate").value("2031-03-21"))
                .andExpect(jsonPath("$.content.list[0].departureDateTime").value("2031-03-22T01:00+08:00"))
                .andExpect(jsonPath("$.content.list[0].cancelEligible").value(true));
        var last = svc.list(101, new MemberOrderReadService.Query(2,2,null,null,null,null));
        assertEquals("901",last.getList().get(0).orderId());
        member.setId(102L);
        mvc.perform(get(path)).andExpect(status().isOk()).andExpect(jsonPath("$.content.total").value(1))
                .andExpect(jsonPath("$.content.list[0].orderState").value("ISSUED"))
                .andExpect(jsonPath("$.content.list[0].cancelEligible").value(false));
    }

    @Test void boundedTrialBacktracksAndDistinguishesExhaustionFromNoSolution() {
        // 第一个请求若拿走唯一全程空座，后面的两人就冲突，必须回溯改配。
        var possible = verify(List.of(new Need(1,3,1,2), new Need(2,4,2,2)),
                Map.of(1,2,2,3,3,2), List.of("0000","0001","0100"));
        assertEquals("FEASIBLE_AT_CHECK", possible.status());
        var rows = new ArrayList<>(Collections.nCopies(8, "0000"));
        rows.add("0101");
        var limited = verify(List.of(new Need(1,3,5,8), new Need(2,4,4,8)), Map.of(1,8,2,9,3,8), rows);
        assertEquals("UNVERIFIED", limited.status());
        assertEquals("SEARCH_BUDGET", limited.reason());
    }
}
