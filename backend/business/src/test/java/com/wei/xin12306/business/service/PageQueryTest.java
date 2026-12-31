package com.wei.xin12306.business.service;

import com.github.pagehelper.PageHelper;
import com.github.pagehelper.PageInterceptor;
import com.wei.xin12306.business.mapper.DailyTrainSeatMapper;
import com.wei.xin12306.business.req.DailyTrainSeatQueryReq;
import com.wei.xin12306.business.req.SeatSellReq;
import com.wei.xin12306.business.resp.SeatSellResp;
import com.wei.xin12306.business.mapper.cust.SkTokenMapperCust;
import org.apache.ibatis.executor.statement.StatementHandler;
import org.apache.ibatis.plugin.*;
import org.springframework.dao.DataAccessException;
import java.sql.Connection;
import java.util.ArrayList;
import com.wei.xin12306.business.req.SkTokenQueryReq;
import com.wei.xin12306.business.resp.SkTokenQueryResp;
import com.wei.xin12306.common.util.PageQuery;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

class PageQueryTest {
    // 查看实际送到 JDBC 的 SQL，避免只计算 Java 方法次数而遗漏 PageHelper 的计数语句。
    @Intercepts(@Signature(type = StatementHandler.class, method = "prepare", args = {Connection.class, Integer.class}))
    static class Statements implements Interceptor {
        final List<String> sql = new ArrayList<>();
        public Object intercept(Invocation call) throws Throwable {
            sql.add(((StatementHandler) call.getTarget()).getBoundSql().getSql());
            return call.proceed();
        }
    }

    @Test void adminBalancesUseOriginalTotalAndOnlyEnrichThisPage() throws Exception {
        // 实际 Mapper + PageHelper：第二页既有旧令牌又有分片令牌，不能把当前页大小当作总数。
        var ds = new SingleConnectionDataSource("jdbc:h2:mem:;MODE=MySQL", "sa", "", true);
        try {
            var jdbc = new JdbcTemplate(ds);
            jdbc.execute("CREATE TABLE sk_token(id BIGINT, date DATE, train_code VARCHAR, count INT, create_time TIMESTAMP, update_time TIMESTAMP)");
            jdbc.execute("CREATE TABLE sk_token_shard(date DATE, train_code VARCHAR, remaining INT)");
            jdbc.update("INSERT INTO sk_token(id,date,train_code,count) SELECT X,CURRENT_DATE,CONCAT('T',X),7 FROM SYSTEM_RANGE(1,4)");
            jdbc.update("INSERT INTO sk_token_shard VALUES(CURRENT_DATE,'T2',2),(CURRENT_DATE,'T2',3)");
            // 同车次但不同日期的额度不能加入本页；页外超大额度不应造成当前页溢出。
            jdbc.update("INSERT INTO sk_token_shard VALUES(CURRENT_DATE-1,'T2',9),(CURRENT_DATE,'T3',0),"
                    + "(CURRENT_DATE,'T4',2147483647),(CURRENT_DATE,'T4',1)");
            var statements = new Statements();
            var factory = new SqlSessionFactoryBean();
            factory.setDataSource(ds);
            factory.setMapperLocations(new ClassPathResource("mapper/cust/SkTokenMapperCust.xml"));
            factory.setPlugins(new PageInterceptor(), statements);
            var service = new SkTokenService();
            setField(service, "skTokenMapperCust", new SqlSessionTemplate(factory.getObject()).getMapper(SkTokenMapperCust.class));
            var req = new SkTokenQueryReq();
            req.setPage(2);
            req.setSize(2);
            var result = service.queryList(req);
            assertEquals(4L, result.getTotal());
            assertEquals(List.of(2L, 1L), result.getList().stream().map(SkTokenQueryResp::getId).toList());
            assertEquals(List.of(5, 7), result.getList().stream().map(SkTokenQueryResp::getCount).toList());
            assertEquals(2, statements.sql.size());
            assertFalse(statements.sql.get(0).contains("sk_token_shard"));
            assertTrue(statements.sql.get(1).contains("sk_token_shard"));
            statements.sql.clear();
            req.setPage(3);
            var empty = service.queryList(req);
            assertEquals(4L, empty.getTotal());
            assertTrue(empty.getList().isEmpty());
            assertEquals(1, statements.sql.size());
            req.setPage(1);
            // 与原来 getInt 的语义一致，不能溢出变负值；修复数据后同一线程能继续查询。
            assertThrows(DataAccessException.class, () -> service.queryList(req));
            jdbc.update("DELETE FROM sk_token_shard WHERE train_code='T4' AND remaining=1");
            req.setSize(100);
            statements.sql.clear();
            var all = service.queryList(req);
            assertEquals(2, statements.sql.size());
            assertEquals(List.of(Integer.MAX_VALUE, 0, 5, 7), all.getList().stream().map(SkTokenQueryResp::getCount).toList());
        } finally {
            ds.destroy();
        }
    }

    @Test void saleShowsLiveSeatsForOneDepartureAfterAnAdminPage() throws Exception {
        var ds = new SingleConnectionDataSource("jdbc:h2:mem:;MODE=MySQL", "sa", "", true);
        try {
            var jdbc = new JdbcTemplate(ds);
            jdbc.execute("CREATE TABLE daily_train_seat(id BIGINT, date DATE, train_code VARCHAR, carriage_index INT,"
                    + "`row` VARCHAR, col VARCHAR, seat_type VARCHAR, carriage_seat_index INT, sell VARCHAR,"
                    + "create_time TIMESTAMP, update_time TIMESTAMP)");
            // 故意乱序写入，并混入相同车次的次日座位和当日另一车次。
            jdbc.update("INSERT INTO daily_train_seat(id,date,train_code,carriage_index,`row`,col,seat_type,carriage_seat_index,sell) VALUES"
                    + "(1,CURRENT_DATE,'G1',2,'01','A','1',1,'00'),(2,CURRENT_DATE,'G1',1,'01','C','2',2,'01'),"
                    + "(3,CURRENT_DATE,'G1',1,'01','A','2',1,'10'),(4,CURRENT_DATE+1,'G1',1,'01','A','2',1,'11'),"
                    + "(5,CURRENT_DATE,'G2',1,'01','A','2',1,'11')");
            var factory = new SqlSessionFactoryBean();
            factory.setDataSource(ds);
            factory.setMapperLocations(new ClassPathResource("mapper/DailyTrainSeatMapper.xml"));
            factory.setPlugins(new PageInterceptor());
            var service = new DailyTrainSeatService();
            setField(service, "dailyTrainSeatMapper", new SqlSessionTemplate(factory.getObject()).getMapper(DailyTrainSeatMapper.class));
            var page = new DailyTrainSeatQueryReq();
            page.setPage(2);
            page.setSize(1);
            page.setTrainCode("G1");
            var result = service.queryList(page);
            assertEquals(4L, result.getTotal());
            assertEquals(3L, result.getList().get(0).getId());
            var sale = new SeatSellReq();
            sale.setTrainCode("G1");
            sale.setDate(jdbc.queryForObject("SELECT CURRENT_DATE", java.sql.Date.class));
            var seats = service.querySeatSell(sale);
            assertEquals(List.of("10", "01", "00"), seats.stream().map(SeatSellResp::getSell).toList());
            assertEquals("2", seats.get(0).getSeatType());
            assertEquals(2, seats.get(2).getCarriageIndex());
            jdbc.update("UPDATE daily_train_seat SET sell='11' WHERE id=3");
            assertEquals("11", service.querySeatSell(sale).get(0).getSell());
        } finally {
            ds.destroy();
        }
    }

    @Test void earlyMapperFailureDoesNotPaginateAnotherRequestOnTheSameThread() {
        var req = new SkTokenQueryReq();
        req.setPage(2);
        req.setSize(1);
        assertThrows(IllegalStateException.class, () -> PageQuery.select(req, SkTokenQueryResp.class,
                () -> { throw new IllegalStateException("before MyBatis"); }));
        assertNull(PageHelper.getLocalPage());
    }
}
