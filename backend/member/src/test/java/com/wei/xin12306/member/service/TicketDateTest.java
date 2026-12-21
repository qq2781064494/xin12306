package com.wei.xin12306.member.service;

import com.wei.xin12306.common.req.MemberTicketReq;
import com.wei.xin12306.member.domain.Ticket;
import org.apache.ibatis.builder.xml.XMLMapperBuilder;
import org.apache.ibatis.session.Configuration;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;
import java.sql.Date;
import java.util.List;
import java.util.Map;
import static org.junit.jupiter.api.Assertions.*;

/** Validate durable payload compatibility and both single/batch Member SQL mappings without services. */
class TicketDateTest {
    @Test
    void oldOutboxPayloadFallsBackToItsRunDate() {
        var request = new MemberTicketReq();
        request.setTrainDate(Date.valueOf("2026-12-20"));
        Ticket ticket = ReflectionTestUtils.invokeMethod(TicketService.class, "newTicket", request);
        assertNotNull(ticket);
        assertEquals(request.getTrainDate(), ticket.getDepartureDate());
        assertEquals(request.getTrainDate(), ticket.getArrivalDate());
        assertNull(request.getDepartureDate(), "Do not mutate an already-hashed durable request");
    }

    @Test
    void crossDayPayloadKeepsAllThreeDates() {
        var request = new MemberTicketReq();
        request.setTrainDate(Date.valueOf("2026-12-20"));
        request.setDepartureDate(Date.valueOf("2026-12-21"));
        request.setArrivalDate(Date.valueOf("2026-12-22"));
        Ticket ticket = ReflectionTestUtils.invokeMethod(TicketService.class, "newTicket", request);
        assertNotNull(ticket);
        assertEquals(request.getTrainDate(), ticket.getTrainDate());
        assertEquals(request.getDepartureDate(), ticket.getDepartureDate());
        assertEquals(request.getArrivalDate(), ticket.getArrivalDate());
    }

    @Test
    void batchInsertIncludesTravelDatesAndSelectiveUpdatesPreserveUnspecifiedDates() {
        var configuration = new Configuration();
        String resource = "mapper/TicketMapper.xml";
        try (var input = getClass().getClassLoader().getResourceAsStream(resource)) {
            assertNotNull(input);
            new XMLMapperBuilder(input, configuration, resource, configuration.getSqlFragments()).parse();
        } catch (java.io.IOException failure) {
            throw new IllegalStateException(failure);
        }
        String namespace = "com.wei.xin12306.member.mapper.TicketMapper.";
        var ticket = new Ticket();
        ticket.setId(1L);
        ticket.setUpdateTime(new java.util.Date());
        String update = configuration.getMappedStatement(namespace + "updateByPrimaryKeySelective").getBoundSql(ticket).getSql();
        assertFalse(update.contains("departure_date"));
        assertFalse(update.contains("arrival_date"));
        String batch = configuration.getMappedStatement(namespace + "insertMany")
                .getBoundSql(Map.of("tickets", List.of(ticket))).getSql();
        assertTrue(batch.contains("departure_date"));
        assertTrue(batch.contains("arrival_date"));
    }
}
