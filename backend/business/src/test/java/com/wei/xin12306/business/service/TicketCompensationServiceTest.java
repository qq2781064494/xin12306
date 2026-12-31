package com.wei.xin12306.business.service;

import com.alibaba.fastjson.JSON;
import com.wei.xin12306.common.req.MemberTicketBatchReq;
import com.wei.xin12306.common.req.MemberTicketReq;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

/** 隔离 H2，实际执行补偿、退款及提交；不启动服务或连接开发库。 */
public class TicketCompensationServiceTest {
    private final SingleConnectionDataSource data = new SingleConnectionDataSource(
            "jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL;DATABASE_TO_LOWER=TRUE", "sa", "", true);
    private final JdbcTemplate jdbc = new JdbcTemplate(data);
    private final TransactionTemplate tx = new TransactionTemplate(new DataSourceTransactionManager(data));
    private final TicketCompensationService service = new TicketCompensationService();
    private final MemberTicketBatchReq batch = new MemberTicketBatchReq();
    private String reserved;

    // H2 缺少 MySQL 的 JSON_LENGTH；此处只读取订单中的乘客数组长度。
    public static int ticketCount(String tickets) { return JSON.parseArray(tickets).size(); }

    @AfterEach void close() { data.destroy(); }

    private void prepare(int stops, int seats) {
        var quota = new SkTokenService();
        setField(quota, "jdbc", jdbc);
        setField(service, "jdbc", jdbc);
        setField(service, "skTokenService", quota);
        jdbc.execute("CREATE ALIAS JSON_LENGTH FOR \"" + getClass().getName() + ".ticketCount\"");
        jdbc.execute("CREATE TABLE confirm_order(id BIGINT PRIMARY KEY,date DATE,train_code VARCHAR,daily_train_ticket_id BIGINT,"
                + "status VARCHAR,tickets VARCHAR,admission_shares VARCHAR,update_time TIMESTAMP)");
        jdbc.execute("CREATE TABLE ticket_outbox(order_id BIGINT PRIMARY KEY,delivery_state VARCHAR)");
        jdbc.execute("CREATE TABLE sk_token(date DATE,train_code VARCHAR,count INT)");
        jdbc.execute("CREATE TABLE daily_train_seat(id BIGINT PRIMARY KEY,date DATE,train_code VARCHAR,"
                + "carriage_index INT,`row` VARCHAR,col VARCHAR,seat_type VARCHAR,sell VARCHAR(512),update_time TIMESTAMP)");
        jdbc.execute("CREATE TABLE daily_train_ticket(id BIGINT PRIMARY KEY,date DATE,train_code VARCHAR,"
                + "start_index INT,end_index INT,ydz INT,edz INT,rw INT,yw INT,yz INT,update_time TIMESTAMP)");
        var rows = new ArrayList<Object[]>();
        for (int from = 1; from < stops; from++) {
            for (int to = from + 1; to <= stops; to++) {
                rows.add(new Object[]{from * 1000 + to, from, to});
            }
        }
        jdbc.batchUpdate("INSERT INTO daily_train_ticket VALUES(?,CURRENT_DATE,'T1',?,?,0,0,0,0,0,NULL)", rows);
        rows.clear();
        // 释放 [2, stops-1)，相邻两段保留其他订单的占用。其他座位覆盖五种席别和不同位图长度。
        reserved = "0" + "1".repeat(stops - 1);
        var random = new Random(12306);
        for (int i = 0; i < seats; i++) {
            var bits = new StringBuilder("0");
            for (int j = 1; j < stops + i % 3; j++) { bits.append(random.nextInt(5) == 0 ? '1' : '0'); }
            rows.add(new Object[]{i, i / 100 + 1, Integer.toString(i % 100 / 5 + 1),
                    "ABCDF".substring(i % 5, i % 5 + 1), Integer.toString(i % 5 + 1), i == 0 ? reserved : bits.toString()});
        }
        jdbc.batchUpdate("INSERT INTO daily_train_seat VALUES(?,CURRENT_DATE,'T1',?,?,?,?,?,NULL)", rows);
        jdbc.update("INSERT INTO confirm_order VALUES(1,CURRENT_DATE,'T1',?,'W','[{}]',NULL,NULL)", 2000 + stops - 1);
        jdbc.update("INSERT INTO sk_token VALUES(CURRENT_DATE,'T1',0)");
        jdbc.update("INSERT INTO ticket_outbox VALUES(1,'PENDING')");
        var ticket = new MemberTicketReq();
        ticket.setCarriageIndex(1);
        ticket.setSeatRow("1");
        ticket.setSeatCol("A");
        batch.setOrderId(1L);
        batch.setTickets(List.of(ticket));
    }

    private void compensate() { tx.executeWithoutResult(status -> service.compensate(batch)); }

    @ParameterizedTest @CsvSource({"8,56", "37,56", "37,1000"})
    void allIntervalsMatchPhysicalSeatsAndRefundOnce(int stops, int seats) {
        prepare(stops, seats);
        if (Boolean.getBoolean("compensation.benchmark")) { measure(stops, seats); }
        compensate();
        compensate();
        assertEquals("F", jdbc.queryForObject("SELECT status FROM confirm_order", String.class));
        assertEquals(1, jdbc.queryForObject("SELECT count FROM sk_token", Integer.class));
        assertEquals("COMPENSATED", jdbc.queryForObject("SELECT delivery_state FROM ticket_outbox", String.class));
        var bits = jdbc.queryForList("SELECT sell FROM daily_train_seat ORDER BY id", String.class);
        assertEquals("01" + "0".repeat(stops - 3) + "1", bits.get(0));
        // 独立按每个站对截取实际座位位图核验，避免让参考答案复用生产算法。
        jdbc.query("SELECT start_index,end_index,ydz,edz,rw,yw,yz FROM daily_train_ticket", rs -> {
            int from = rs.getInt(1), to = rs.getInt(2);
            int[] expected = new int[5];
            for (int i = 0; i < bits.size(); i++) {
                if (!bits.get(i).substring(from, to).contains("1")) { expected[i % 5]++; }
            }
            for (int i = 0; i < 5; i++) { assertEquals(expected[i], rs.getInt(i + 3)); }
        });
    }

    @ParameterizedTest @CsvSource({"lastBatch", "refund"})
    void failureRollsBackSeatAndEveryInventoryBatch(String failure) {
        prepare(37, 10);
        if ("lastBatch".equals(failure)) {
            // 最后一行故意违反约束，覆盖前两批已执行、第三批失败的路径。
            jdbc.execute("ALTER TABLE daily_train_ticket ADD CHECK(id <> 36037 OR update_time IS NULL)");
            assertThrows(DataAccessException.class, this::compensate);
        } else {
            jdbc.update("DELETE FROM sk_token");
            assertThrows(IllegalStateException.class, this::compensate);
        }
        assertEquals("W", jdbc.queryForObject("SELECT status FROM confirm_order", String.class));
        assertEquals("PENDING", jdbc.queryForObject("SELECT delivery_state FROM ticket_outbox", String.class));
        assertEquals(reserved, jdbc.queryForObject("SELECT sell FROM daily_train_seat WHERE id=0", String.class));
        assertEquals(0, jdbc.queryForObject("SELECT SUM(ydz+edz+rw+yw+yz) FROM daily_train_ticket", Integer.class));
    }

    @Test void truncatedBitmapBlocksCompensationButMissingIntervalsAreNotInvented() {
        prepare(8, 10);
        jdbc.update("UPDATE daily_train_seat SET sell='0000' WHERE id=3");
        assertThrows(IndexOutOfBoundsException.class, this::compensate);
        assertEquals(reserved, jdbc.queryForObject("SELECT sell FROM daily_train_seat WHERE id=0", String.class));
        jdbc.update("UPDATE daily_train_seat SET sell='00000000' WHERE id=3");
        jdbc.update("DELETE FROM daily_train_ticket WHERE id<>2007");
        compensate();
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM daily_train_ticket", Integer.class));
        assertEquals(1, jdbc.queryForObject("SELECT count FROM sk_token", Integer.class));
    }

    private void measure(int stops, int seats) {
        // 用相同输入提交真实事务；每次在计时区间外将本地测试表还原。
        long[] nanos = new long[31];
        for (int i = -40; i < nanos.length; i++) {
            long start = System.nanoTime();
            compensate();
            if (i >= 0) { nanos[i] = System.nanoTime() - start; }
            jdbc.update("UPDATE confirm_order SET status='W',update_time=NULL");
            jdbc.update("UPDATE daily_train_seat SET sell=?,update_time=NULL WHERE id=0", reserved);
            jdbc.update("UPDATE daily_train_ticket SET ydz=0,edz=0,rw=0,yw=0,yz=0,update_time=NULL");
            jdbc.update("UPDATE sk_token SET count=0");
            jdbc.update("UPDATE ticket_outbox SET delivery_state='PENDING'");
        }
        Arrays.sort(nanos);
        System.out.printf(Locale.ROOT, "Compensation: stops=%d seats=%d p50=%.3fms p95=%.3fms%n",
                stops, seats, nanos[15] / 1e6, nanos[29] / 1e6);
    }
}
