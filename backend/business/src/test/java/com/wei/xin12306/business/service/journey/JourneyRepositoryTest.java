package com.wei.xin12306.business.service.journey;

import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.util.ReflectionTestUtils;

import java.math.BigDecimal;
import java.sql.ResultSet;
import java.sql.Time;
import java.time.LocalDate;
import java.util.Map;

import static com.wei.xin12306.business.service.journey.JourneyModel.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 覆盖区间站票瓶颈、缺失容量与跨日数据映射，防止将未知库存当作可售。 */
class JourneyRepositoryTest {
    private final JourneyRepository repository = new JourneyRepository(mock(JdbcTemplate.class));
    private static final LocalDate DAY = LocalDate.of(2027, 1, 1);

    @Test
    void sparseIntervalsKeepBothCoordinatesAndCannotBeChangedByTheCaller() throws Exception {
        // 两组站号的异或值相同，仍然必须拿到各自的完整区间，缺失的区间不能拼接。
        var first = (Ticket) ReflectionTestUtils.invokeMethod(repository, "ticket", row(), Map.of());
        var other = row();
        when(other.getInt("start_index")).thenReturn(5);
        when(other.getInt("end_index")).thenReturn(7);
        Ticket second = ReflectionTestUtils.invokeMethod(repository, "ticket", other, Map.of());
        var entries = new java.util.HashMap<Long, Ticket>();
        entries.put(intervalKey(1, 3), first);
        entries.put(intervalKey(5, 7), second);
        var run = new Run("D1", entries);
        entries.clear();
        assertSame(first, run.interval(1, 3));
        assertSame(second, run.interval(5, 7));
        assertNull(run.interval(1, 7));
        assertNull(run.interval(2, 3));
    }

    private ResultSet row() throws Exception {
        var row = mock(ResultSet.class);
        when(row.getDate("date")).thenReturn(java.sql.Date.valueOf(DAY));
        when(row.getString("train_code")).thenReturn("G1");
        when(row.getString("type")).thenReturn("G");
        when(row.getString("start")).thenReturn("A");
        when(row.getString("end")).thenReturn("B");
        when(row.getTime("start_time")).thenReturn(Time.valueOf("23:00:00"));
        when(row.getTime("end_time")).thenReturn(Time.valueOf("01:00:00"));
        when(row.getInt("start_index")).thenReturn(1);
        when(row.getInt("end_index")).thenReturn(3);
        when(row.getBigDecimal("edz_price")).thenReturn(BigDecimal.TEN);
        // 即使不存在硬座的高铁模板含有一个硬座报价，也不能将它用作高铁站票价。
        when(row.getBigDecimal("yz_price")).thenReturn(BigDecimal.ONE);
        return row;
    }

    @Test
    void standingRequiresCapacityAcrossEverySegmentAndUsesTheBottleneck() throws Exception {
        Ticket ticket = ReflectionTestUtils.invokeMethod(repository, "ticket", row(),
                Map.of(DAY + "/G1", Map.of(1, 6, 2, 2)));
        var standing = ticket.bestOffer(SeatPolicy.STANDING_ONLY, 2);
        assertNotNull(standing);
        assertEquals(2, standing.remaining());
        assertEquals(BigDecimal.TEN, standing.price());
        assertNull(ticket.bestOffer(SeatPolicy.STANDING_ONLY, 3));
        assertNull(ticket.bestOffer(SeatPolicy.SEATED_ONLY, 1));
    }

    @Test
    void missingStandingSegmentCannotBeSold() throws Exception {
        Ticket ticket = ReflectionTestUtils.invokeMethod(repository, "ticket", row(),
                Map.of(DAY + "/G1", Map.of(1, 6)));
        assertNull(ticket.bestOffer(SeatPolicy.STANDING_ONLY, 1));
    }

    @Test
    void legacyOvernightFallbackPreservesRunDayWhileMovingArrivalToTheNextDay() throws Exception {
        Ticket ticket = ReflectionTestUtils.invokeMethod(repository, "ticket", row(), Map.of());
        assertEquals(DAY, ticket.runDate());
        assertEquals(120, ticket.arrival() - ticket.departure());
    }
}
