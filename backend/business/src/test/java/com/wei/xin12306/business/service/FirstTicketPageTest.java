package com.wei.xin12306.business.service;

import com.github.pagehelper.PageInterceptor;
import com.wei.xin12306.business.mapper.DailyTrainTicketMapper;
import com.wei.xin12306.business.req.DailyTrainTicketQueryReq;
import com.wei.xin12306.business.resp.DailyTrainTicketQueryResp;
import org.h2.jdbcx.JdbcConnectionPool;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.List;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 用真实 Mapper 对照首页、跨日边界以及后续页，不依赖开发库或当天时钟。 */
class FirstTicketPageTest {
    @Test
    void emptyCountDoesNotIncludeTicketsCommittedAfterCounting() {
        var mapper = mock(DailyTrainTicketMapper.class);
        var service = new DailyTrainTicketService();
        ReflectionTestUtils.setField(service, "dailyTrainTicketMapper", mapper);
        var req = new DailyTrainTicketQueryReq();
        req.setPage(1);
        req.setSize(10);
        // 模拟从空库启动：第二次查询已经能看到第一批新票。
        when(mapper.countByExample(null)).thenReturn(0L);
        when(mapper.firstPage(9, 10)).thenReturn(List.of(new DailyTrainTicketQueryResp()));
        var page = service.queryList(req);
        assertEquals(0L, page.getTotal());
        assertTrue(page.getList().isEmpty());
        verify(mapper, never()).firstPage(anyInt(), anyInt());
    }

    // 测试使用同一份实际 Mapper，覆盖 PageHelper 和先取票号再读取库存两条路径。
    private DailyTrainTicketService createService(JdbcConnectionPool db) throws Exception {
        var jdbc = new JdbcTemplate(db);
        jdbc.execute("""
                CREATE TABLE daily_train_ticket (id BIGINT PRIMARY KEY, `date` DATE, train_code VARCHAR(10),
                  start_time TIME, start_index INT, end_index INT, `start` VARCHAR, `end` VARCHAR,
                  start_pinyin VARCHAR, end_pinyin VARCHAR, end_time TIME, departure_date DATE, arrival_date DATE,
                  ydz INT, edz INT, yz INT, rw INT, yw INT, ydz_price DECIMAL, edz_price DECIMAL,
                  yz_price DECIMAL, rw_price DECIMAL, yw_price DECIMAL, create_time TIMESTAMP, update_time TIMESTAMP)
                """);
        var factory = new SqlSessionFactoryBean();
        factory.setDataSource(db);
        factory.setMapperLocations(new ClassPathResource("mapper/DailyTrainTicketMapper.xml"));
        factory.setPlugins(new PageInterceptor());
        var service = new DailyTrainTicketService();
        ReflectionTestUtils.setField(service, "dailyTrainTicketMapper",
                new SqlSessionTemplate(factory.getObject()).getMapper(DailyTrainTicketMapper.class));
        return service;
    }

    @Test
    void allPagesUseTheSameRunDayOrderAndReadLiveInventory() throws Exception {
        var db = JdbcConnectionPool.create("jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL", "sa", "");
        try {
            var service = createService(db);
            var jdbc = new JdbcTemplate(db);
            // 每日 5 条，第二页跨日；深页不再按日期截断。主键顺序故意与按时刻排序相反。
            for (int i = 0; i < 25; i++) {
                jdbc.update("INSERT INTO daily_train_ticket(id,`date`,train_code,start_time,start_index,end_index,edz)"
                        + " VALUES(?,?,?, '09:00',1,?,12)", i + 1L, "2031-01-0" + (i / 5 + 1), "G1", 6 - i % 5);
            }
            var req = new DailyTrainTicketQueryReq();
            req.setSize(3);
            var expected = jdbc.queryForList("SELECT id FROM daily_train_ticket ORDER BY `date` DESC,"
                    + "start_time,train_code,start_index,end_index", Long.class);
            var seen = new java.util.ArrayList<Long>();
            for (int n = 1; n <= 9; n++) {
                req.setPage(n);
                var page = service.queryList(req);
                assertEquals(25L, page.getTotal());
                page.getList().forEach(ticket -> seen.add(ticket.getId()));
            }
            assertEquals(expected, seen);
            req.setPage(2);
            jdbc.update("UPDATE daily_train_ticket SET edz=0 WHERE id=?", expected.get(3));
            assertEquals(0, service.queryList(req).getList().get(0).getEdz());
            req.setPage(Integer.MAX_VALUE);
            assertTrue(service.queryList(req).getList().isEmpty());
        } finally {
            db.dispose();
        }
    }

    @Test
    void travelDayMergesOvernightAndLegacyRowsWithoutChangingAdminDates() throws Exception {
        var db = JdbcConnectionPool.create("jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL", "sa", "");
        try {
            var service = createService(db);
            var jdbc = new JdbcTemplate(db);
            // 同一乘车日来自两个始发日；空乘车日只应按始发日命中，次日上车的票不能提前出现。
            jdbc.execute("""
                    INSERT INTO daily_train_ticket (id,`date`,departure_date,train_code,start_time,start_index,end_index) VALUES
                      (1,'2030-12-31','2031-01-01','D2','02:00',2,3),
                      (2,'2031-01-01',NULL,'G1','09:00',1,2),
                      (3,'2031-01-01','2031-01-01','D1','01:00',1,3),
                      (4,'2031-01-01','2031-01-02','K1','06:00',2,4)
                    """);
            var req = new DailyTrainTicketQueryReq();
            req.setDate(java.sql.Date.valueOf("2031-01-01"));
            req.setPage(1);
            req.setSize(2);
            var travel = service.queryForTravelDate(req);
            assertEquals(3L, travel.getTotal());
            assertEquals(List.of(3L, 1L), travel.getList().stream().map(DailyTrainTicketQueryResp::getId).toList());
            assertEquals(List.of(3L, 4L), service.queryList(req).getList().stream()
                    .map(DailyTrainTicketQueryResp::getId).toList());
            req.setPage(2);
            assertEquals(List.of(2L), service.queryForTravelDate(req).getList().stream()
                    .map(DailyTrainTicketQueryResp::getId).toList());
        } finally {
            db.dispose();
        }
    }

    @Test
    void carriesOlderDaysAndPreservesCountAndOrder() throws Exception {
        var db = JdbcConnectionPool.create("jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL", "sa", "");
        try {
            var jdbc = new JdbcTemplate(db);
            var service = createService(db);
            var req = new DailyTrainTicketQueryReq();
            req.setPage(1);
            req.setSize(3);
            assertTrue(service.queryList(req).getList().isEmpty());
            jdbc.execute("""
                    INSERT INTO daily_train_ticket (id,`date`,train_code,start_time,start_index,end_index,yz) VALUES
                      (1,'2030-12-31','G2','09:00',1,2,15),(2,'2030-12-31','G1','09:00',1,3,12),
                      (3,'2030-12-31','G1','09:00',1,2,10),(4,'2031-01-01','G3','23:00',1,2,1)
                    """);
            var first = service.queryList(req);
            assertEquals(4L, first.getTotal());
            assertEquals(1, first.getList().get(0).getYz());
            assertEquals(List.of(4L, 3L, 2L), first.getList().stream().map(DailyTrainTicketQueryResp::getId).toList());
            req.setPage(2);
            assertEquals(1L, service.queryList(req).getList().get(0).getId());
            req.setPage(1);
            req.setSize(10);
            assertEquals(4, service.queryList(req).getList().size());
            req.setTrainCode("G2");
            assertEquals(1L, service.queryList(req).getTotal());

            // 含空乘车日和跨日发车，不能把 NULL 丢掉、重复联接或按始发日排公众结果。
            jdbc.update("UPDATE daily_train_ticket SET `start`='甲', `end`='乙'");
            jdbc.update("UPDATE daily_train_ticket SET departure_date='2031-01-02' WHERE id=1");
            req.setTrainCode(null);
            req.setStart("甲");
            req.setEnd("乙");
            req.setSize(2);
            var publicPage = service.queryForTravelDate(req);
            assertEquals(4L, publicPage.getTotal());
            assertEquals(List.of(1L, 4L), publicPage.getList().stream().map(DailyTrainTicketQueryResp::getId).toList());
            req.setPage(2);
            assertEquals(List.of(3L, 2L), service.queryForTravelDate(req).getList().stream()
                    .map(DailyTrainTicketQueryResp::getId).toList());
            req.setTrainCode("G1");
            assertEquals(2L, service.queryList(req).getTotal());
            assertTrue(service.queryList(req).getList().isEmpty());
        } finally {
            db.dispose();
        }
    }
}
