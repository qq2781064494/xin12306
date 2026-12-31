package com.wei.xin12306.member.controller.feign;

import com.wei.xin12306.common.req.PassengerOwnershipReq;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.Arrays;
import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

/** 真实执行乘客归属查询；每个用例独占一个内存库，避免其他测试影响 SQL 次数。 */
class PassengerOwnershipTest {
    private final SingleConnectionDataSource db = new SingleConnectionDataSource(
            "jdbc:h2:mem:;MODE=MySQL;QUERY_STATISTICS=TRUE", "sa", "", true);
    private final JdbcTemplate jdbc = new JdbcTemplate(db);
    private final FeignTicketController controller = new FeignTicketController();

    @BeforeEach
    void prepare() {
        jdbc.execute("CREATE TABLE passenger(id BIGINT PRIMARY KEY, member_id BIGINT NOT NULL)");
        jdbc.update("INSERT INTO passenger VALUES (1,10),(2,10),(3,10),(4,10),(5,10),(6,20)");
        ReflectionTestUtils.setField(controller, "jdbc", jdbc);
    }

    @AfterEach
    void close() { db.destroy(); }

    private int reads() {
        // 用绑定参数匹配业务 SQL，避免统计查询自身也被计入。
        return jdbc.queryForObject("""
                SELECT COALESCE(SUM(execution_count),0) FROM information_schema.query_statistics
                WHERE LOWER(sql_statement) LIKE ?
                """, Integer.class, "select%from passenger %");
    }

    @Test
    void oneReadPerOrderRegardlessOfGroupSize() {
        var ids = List.of(5L, 3L, 2L, 1L, 4L);
        for (int n = 1; n <= ids.size(); n++) {
            var response = controller.validatePassengers(new PassengerOwnershipReq(10L, ids.subList(0, n)));
            assertTrue(response.isSuccess());
            assertNull(response.getContent());
            assertEquals(n, reads());
        }
        assertTrue(controller.validatePassengers(new PassengerOwnershipReq(10L, List.of(3L, 3L))).isSuccess());
        assertEquals(6, reads());
    }

    @Test
    void rejectsInvalidShapeBeforeQueryAndKeepsOwnershipErrorsDistinct() {
        for (var invalid : List.of(new PassengerOwnershipReq(null, List.of(1L)),
                new PassengerOwnershipReq(10L, null), new PassengerOwnershipReq(10L, List.of()),
                new PassengerOwnershipReq(10L, List.of(1L, 1L, 1L, 1L, 1L, 1L)))) {
            assertEquals("Invalid passenger set", assertThrows(IllegalArgumentException.class,
                    () -> controller.validatePassengers(invalid)).getMessage());
        }
        assertEquals(0, reads());
        for (var ids : List.of(Arrays.asList((Long) null), List.of(6L), List.of(99L),
                Arrays.asList(1L, null), List.of(1L, 99L), List.of(1L, 1L, 6L))) {
            assertEquals("Passenger does not belong to member", assertThrows(IllegalArgumentException.class,
                    () -> controller.validatePassengers(new PassengerOwnershipReq(10L, ids))).getMessage());
        }
    }

    @Test
    void batchKeepsInputOrderAndChecksSharedIdsPerMember() {
        var response = controller.validatePassengersBatch(Arrays.asList(new PassengerOwnershipReq(10L, List.of(1L)),
                new PassengerOwnershipReq(20L, List.of(1L)), null, new PassengerOwnershipReq(10L, List.of(99L)),
                new PassengerOwnershipReq(20L, List.of(6L, 6L)), new PassengerOwnershipReq(10L, Arrays.asList(1L, null))));
        assertEquals(List.of(true, false, false, false, true, false), response.getContent());
        assertEquals(1, reads());
    }
}
