package com.wei.xin12306.business.service;

import com.github.pagehelper.PageHelper;
import com.wei.xin12306.business.domain.*;
import com.wei.xin12306.business.mapper.DailyTrainSeatMapper;
import com.wei.xin12306.business.mapper.DailyTrainTicketMapper;
import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import com.wei.xin12306.business.req.DailyTrainTicketQueryReq;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.util.ReflectionTestUtils;
import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalTime;
import java.util.Date;
import java.util.List;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Regression coverage for distinct run/boarding dates, multi-day durations and immutable inventories. */
class FixedTimetableTest {
    private static Date date(String day) { return TimetableTime.date(LocalDate.parse(day)); }
    private static Date clock(String time) {
        return Date.from(LocalDate.of(1970, 1, 1).atTime(LocalTime.parse(time)).atZone(TimetableTime.ZONE).toInstant());
    }
    private static TrainStation stop(int index, String name, String arrival, int arrivalDay, String departure, int departureDay) {
        var stop = new TrainStation();
        stop.setIndex(index);
        stop.setName(name);
        stop.setNamePinyin(name);
        stop.setInTime(arrival == null ? null : clock(arrival));
        stop.setOutTime(departure == null ? null : clock(departure));
        stop.setArrivalDayOffset(arrivalDay);
        stop.setDepartureDayOffset(departureDay);
        return stop;
    }
    private static List<TrainStation> multiDay() {
        return List.of(stop(1, "A", null, 0, "23:00", 0),
                stop(2, "B", "23:55", 1, "00:10", 2),
                stop(3, "C", "08:00", 2, null, 2));
    }
    @AfterEach
    void clearPagination() { PageHelper.clearPage(); }

    @Test
    void timetableSupportsTwoMidnightsAndADepartureAfterTheArrivalDay() {
        var stops = multiDay();
        assertDoesNotThrow(() -> TimetableTime.validate(stops));
        assertEquals(1495, TimetableTime.runningMinutes(stops.get(0), stops.get(1)));
        assertEquals(470, TimetableTime.runningMinutes(stops.get(1), stops.get(2)));
        assertEquals(date("2027-01-02"), TimetableTime.atDay(date("2026-12-31"), 2));
    }

    @Test
    void invalidDayOffsetsAndStationOrderingAreRejectedBeforeGeneratingStock() {
        var stops = multiDay();
        stops.get(1).setArrivalDayOffset(0);
        stops.get(1).setDepartureDayOffset(0);
        stops.get(1).setInTime(clock("22:00"));
        assertThrows(IllegalArgumentException.class, () -> TimetableTime.validate(stops));
        assertThrows(IllegalArgumentException.class, () -> TimetableTime.atDay(date("2026-12-20"), -1));
        var gap = multiDay();
        gap.get(1).setIndex(4);
        assertThrows(IllegalArgumentException.class, () -> TimetableTime.validate(gap));
    }

    @Test
    void eachIntervalGetsActualDatesWhileRepeatedRunsKeepIndependentSimulatedStock() {
        var service = new DailyTrainTicketService();
        var mapper = mock(DailyTrainTicketMapper.class);
        var stations = mock(TrainStationService.class);
        var seats = mock(DailyTrainSeatService.class);
        ReflectionTestUtils.setField(service, "dailyTrainTicketMapper", mapper);
        ReflectionTestUtils.setField(service, "trainStationService", stations);
        ReflectionTestUtils.setField(service, "dailyTrainSeatService", seats);
        when(stations.selectByTrainCode("D1")).thenReturn(multiDay());
        when(seats.countSeat(any(), eq("D1"), eq("2"))).thenReturn(40);
        when(mapper.insertMany(anyList())).thenAnswer(call -> ((List<?>) call.getArgument(0)).size());
        var train = new DailyTrain();
        train.setType("D");
        service.genDaily(train, date("2026-12-31"), "D1");
        service.genDaily(train, date("2027-01-01"), "D1");
        @SuppressWarnings("unchecked")
        ArgumentCaptor<List<DailyTrainTicket>> batches = ArgumentCaptor.forClass(List.class);
        verify(mapper, times(2)).insertMany(batches.capture());
        var routes = batches.getAllValues().stream().flatMap(List::stream).toList();
        var first = routes.get(2);
        assertEquals("B", first.getStart());
        assertEquals(date("2026-12-31"), first.getDate());
        assertEquals(date("2027-01-02"), first.getDepartureDate());
        assertEquals(date("2027-01-02"), first.getArrivalDate());
        assertEquals(40, first.getEdz());
        assertTrue(first.getEdzPrice().compareTo(BigDecimal.ZERO) > 0);
        var following = routes.get(5);
        assertEquals(date("2027-01-01"), following.getDate());
        assertEquals(date("2027-01-03"), following.getDepartureDate());
        assertEquals(40, following.getEdz());
        assertNotEquals(first.getId(), following.getId());
        verify(seats, times(10)).countSeat(any(), eq("D1"), anyString());
    }

    @Test
    void mixedMileageKeepsExplicitZeroAndRoundsOnlyTheFullFare() {
        var service = new DailyTrainTicketService();
        var mapper = mock(DailyTrainTicketMapper.class);
        ReflectionTestUtils.setField(service, "dailyTrainTicketMapper", mapper);
        when(mapper.insertMany(anyList())).thenAnswer(call -> ((List<?>) call.getArgument(0)).size());
        var stops = List.of(stop(1, "A", null, 0, "23:52", 0), stop(2, "B", "23:54", 0, "23:59", 0),
                stop(3, "C", "00:00", 1, "00:02", 1), stop(4, "D", "00:10", 1, null, 1));
        stops.get(1).setKm(new BigDecimal("0.10"));
        stops.get(3).setKm(BigDecimal.ZERO);
        var train = new DailyTrain();
        train.setType("D");
        service.genDaily(train, date("2031-12-31"), "D1", stops, type -> -1);
        @SuppressWarnings("unchecked")
        ArgumentCaptor<List<DailyTrainTicket>> rows = ArgumentCaptor.forClass(List.class);
        verify(mapper).insertMany(rows.capture());
        // AB 为 0.1 km，BC 按 1 分钟折为 0.5 km，CD 明确是零。AC 不能按 0.02+0.08 算。
        assertEquals(List.of("0.02", "0.09", "0.09", "0.08", "0.08", "0.00"),
                rows.getValue().stream().map(ticket -> ticket.getYzPrice().toPlainString()).toList());
        assertTrue(rows.getValue().stream().allMatch(ticket -> ticket.getYz() == 0));
        assertEquals(date("2032-01-01"), rows.getValue().get(1).getArrivalDate());
        assertNull(stops.get(2).getKm());
    }

    @Test
    void longRouteWritesEveryIntervalAcrossBatchBoundaries() {
        var service = new DailyTrainTicketService();
        var mapper = mock(DailyTrainTicketMapper.class);
        var stations = mock(TrainStationService.class);
        var seats = mock(DailyTrainSeatService.class);
        ReflectionTestUtils.setField(service, "dailyTrainTicketMapper", mapper);
        ReflectionTestUtils.setField(service, "trainStationService", stations);
        ReflectionTestUtils.setField(service, "dailyTrainSeatService", seats);
        var stops = new java.util.ArrayList<TrainStation>();
        for (int i = 1; i <= 24; i++) {
            var time = LocalTime.of(6, 0).plusMinutes(i * 10);
            stops.add(stop(i, "S" + i, i == 1 ? null : time.minusMinutes(1).toString(), 0,
                    i == 24 ? null : time.toString(), 0));
        }
        when(stations.selectByTrainCode("D1")).thenReturn(stops);
        when(mapper.insertMany(anyList())).thenAnswer(call -> ((List<?>) call.getArgument(0)).size());
        var train = new DailyTrain();
        train.setType("D");
        service.genDaily(train, date("2026-12-21"), "D1");
        @SuppressWarnings("unchecked")
        ArgumentCaptor<List<DailyTrainTicket>> batches = ArgumentCaptor.forClass(List.class);
        verify(mapper, times(2)).insertMany(batches.capture());
        var intervals = batches.getAllValues().stream().flatMap(List::stream).toList();
        assertEquals(276, intervals.size());
        assertEquals(276, intervals.stream().map(r -> r.getStartIndex() + ":" + r.getEndIndex()).distinct().count());
        assertTrue(intervals.stream().anyMatch(r -> r.getStartIndex() == 1 && r.getEndIndex() == 24));
        verify(seats, times(5)).countSeat(any(), eq("D1"), anyString());
        verify(mapper, never()).insert(any());
    }

    @Test
    void copiedSeatsKeepTemplateOrderAndRejectShortWritesAcrossBatches() {
        var service = new DailyTrainSeatService();
        var mapper = mock(DailyTrainSeatMapper.class);
        ReflectionTestUtils.setField(service, "dailyTrainSeatMapper", mapper);
        var seats = new java.util.ArrayList<TrainSeat>();
        // 两节车厢，模板 ID 有间隔；第二批只剩一席，模拟数据库未写入这一行。
        for (int i = 0; i < 257; i++) {
            var seat = new TrainSeat();
            seat.setId(10L * i);
            seat.setTrainCode("D1");
            seat.setCarriageIndex(i / 200 + 1);
            seat.setCarriageSeatIndex(i % 200 + 1);
            seat.setSeatType(i < 200 ? "2" : "1");
            int width = i < 200 ? 5 : 4;
            seat.setRow(String.valueOf(i % 200 / width + 1));
            seat.setCol(String.valueOf((i < 200 ? "ABCDF" : "ACDF").charAt(i % width)));
            seats.add(seat);
        }
        var day = date("2031-01-01");
        when(mapper.insertMany(anyList())).thenReturn(256, 0);
        assertThrows(IllegalStateException.class, () -> service.genDaily(day, "D1", 10, seats));
        @SuppressWarnings("unchecked")
        ArgumentCaptor<List<DailyTrainSeat>> writes = ArgumentCaptor.forClass(List.class);
        verify(mapper, times(2)).insertMany(writes.capture());
        var rows = writes.getAllValues().stream().flatMap(List::stream).toList();
        assertEquals(257, rows.size());
        assertEquals(257, rows.stream().map(DailyTrainSeat::getId).distinct().count());
        for (int i = 0; i < rows.size(); i++) {
            var expected = seats.get(i);
            var actual = rows.get(i);
            assertEquals(List.of(expected.getTrainCode(), expected.getCarriageIndex(), expected.getCarriageSeatIndex(),
                            expected.getRow(), expected.getCol(), expected.getSeatType(), day, "0000000000"),
                    List.of(actual.getTrainCode(), actual.getCarriageIndex(), actual.getCarriageSeatIndex(),
                            actual.getRow(), actual.getCol(), actual.getSeatType(), actual.getDate(), actual.getSell()));
        }
        // 重试成功时容量要涵盖两个批次，不能带入上次失败的部分统计。
        when(mapper.insertMany(anyList())).thenReturn(256, 1);
        assertEquals(java.util.Map.of("1", 57, "2", 200), service.genDaily(day, "D1", 10, seats));
    }

    @Test
    void publicSearchFiltersBoardingDateButAdminStillFiltersRunDate() {
        var service = new DailyTrainTicketService();
        var mapper = mock(DailyTrainTicketMapper.class);
        ReflectionTestUtils.setField(service, "dailyTrainTicketMapper", mapper);
        when(mapper.selectByExample(any())).thenReturn(List.of());
        var request = new DailyTrainTicketQueryReq();
        request.setDate(date("2026-12-21"));
        request.setStart("B");
        request.setEnd("C");
        request.setPage(1);
        request.setSize(10);
        service.queryForTravelDate(request);
        PageHelper.clearPage();
        service.queryList(request);
        var queries = ArgumentCaptor.forClass(DailyTrainTicketExample.class);
        verify(mapper, times(2)).selectByExample(queries.capture());
        var travel = queries.getAllValues().get(0).getOredCriteria();
        assertTrue(queries.getAllValues().get(0).getOrderByClause().startsWith("COALESCE(departure_date"));
        assertEquals(2, travel.size(), "Legacy NULL boarding dates need their own constrained branch");
        assertTrue(travel.get(0).getAllCriteria().stream().anyMatch(c -> "departure_date =".equals(c.getCondition())));
        assertTrue(travel.stream().allMatch(c -> c.getAllCriteria().stream().anyMatch(v -> "`start` =".equals(v.getCondition()))));
        assertTrue(queries.getAllValues().get(1).getOredCriteria().get(0).getAllCriteria().stream()
                .anyMatch(c -> "`date` =".equals(c.getCondition())));
    }

    @Test
    void issuancePayloadKeepsOriginalRunDateAndActualTravelDates() {
        var route = new DailyTrainTicket();
        route.setDate(date("2026-12-20"));
        route.setDepartureDate(date("2026-12-21"));
        route.setArrivalDate(date("2026-12-22"));
        var payload = AfterConfirmOrderService.ticketFor(new ConfirmOrder(), route, new DailyTrainSeat(), new ConfirmOrderTicketReq());
        assertEquals(route.getDate(), payload.getTrainDate());
        assertEquals(route.getDepartureDate(), payload.getDepartureDate());
        assertEquals(route.getArrivalDate(), payload.getArrivalDate());
    }

    @Test
    void repeatedGenerationDoesNotTouchExistingInventoryOrAdmissionBudget() {
        var service = new DailyTrainService();
        var jdbc = mock(JdbcTemplate.class);
        var tokens = mock(SkTokenService.class);
        var stations = mock(TrainStationService.class);
        ReflectionTestUtils.setField(service, "jdbc", jdbc);
        ReflectionTestUtils.setField(service, "skTokenService", tokens);
        ReflectionTestUtils.setField(service, "trainStationService", stations);
        var train = new Train();
        train.setId(1L);
        train.setCode("D1");
        when(jdbc.queryForObject(anyString(), eq(Boolean.class), any(), any())).thenReturn(true);
        service.genDailyTrain(date("2026-12-20"), train);
        verifyNoInteractions(tokens, stations);
        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @Test
    void initialWindowIncludesDeparturesFromEarlierDays() {
        var service = spy(new DailyTrainService());
        var jdbc = mock(JdbcTemplate.class);
        ReflectionTestUtils.setField(service, "jdbc", jdbc);
        when(jdbc.queryForObject(anyString(), eq(Integer.class))).thenReturn(2);
        doNothing().when(service).genDaily(any());
        service.ensureWindow(LocalDate.of(2026, 12, 21), 2);
        var dates = ArgumentCaptor.forClass(Date.class);
        verify(service, times(4)).genDaily(dates.capture());
        assertEquals(List.of(date("2026-12-19"), date("2026-12-20"), date("2026-12-21"), date("2026-12-22")), dates.getAllValues());
    }

    @Test
    void dailyBatchContinuesPastAnIncompleteTemplateAndReportsTheUnfinishedRuns() {
        var service = spy(new DailyTrainService());
        var jdbc = mock(JdbcTemplate.class);
        var templates = mock(TrainService.class);
        var transactions = mock(org.springframework.transaction.support.TransactionTemplate.class);
        ReflectionTestUtils.setField(service, "jdbc", jdbc);
        ReflectionTestUtils.setField(service, "trainService", templates);
        ReflectionTestUtils.setField(service, "transactionTemplate", transactions);
        when(jdbc.queryForObject(anyString(), eq(Integer.class))).thenReturn(0);
        var ready = new Train();
        ready.setCode("G1");
        var incomplete = new Train();
        incomplete.setCode("G2");
        when(templates.selectAll()).thenReturn(List.of(ready, incomplete));
        when(transactions.execute(any())).thenAnswer(call ->
                ((org.springframework.transaction.support.TransactionCallback<?>) call.getArgument(0))
                        .doInTransaction(mock(org.springframework.transaction.TransactionStatus.class)));
        doReturn(true, false).when(service).genDailyTrain(any(), eq(ready));
        doThrow(new IllegalArgumentException("missing stops")).when(service).genDailyTrain(any(), eq(incomplete));
        var updates = new java.util.ArrayList<DailyTrainService.GenerationProgress>();
        var result = service.generateWindow(LocalDate.of(2026, 12, 21), 2, updates::add);
        assertEquals(4, result.total());
        assertEquals(4, result.completed());
        assertEquals(1, result.created());
        assertEquals(1, result.skipped());
        assertEquals(2, result.failed());
        assertTrue(result.errorMessage().contains("G2"));
        assertEquals(5, updates.size());
    }
}
