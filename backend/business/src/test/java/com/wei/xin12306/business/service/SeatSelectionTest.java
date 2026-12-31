package com.wei.xin12306.business.service;

import com.wei.xin12306.business.domain.ConfirmOrder;
import com.wei.xin12306.business.domain.DailyTrainCarriage;
import com.wei.xin12306.business.domain.DailyTrainSeat;
import com.wei.xin12306.business.domain.DailyTrainTicket;
import com.wei.xin12306.business.mapper.ConfirmOrderMapper;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Pure unit regression for relative-seat requests; never starts services or touches any database. */
class SeatSelectionTest {
    @Test
    void emptyTrainHasZeroSeatsRatherThanNegativeInventorySentinel() {
        var mapper = mock(com.wei.xin12306.business.mapper.DailyTrainSeatMapper.class);
        var service = new DailyTrainSeatService();
        ReflectionTestUtils.setField(service, "dailyTrainSeatMapper", mapper);
        when(mapper.countByExample(any())).thenReturn(0L);
        // genDaily uses this count to initialize both per-type stock and the admission budget.
        assertEquals(0, service.countSeat(new Date(), "EMPTY"));
        assertEquals(0, service.countSeat(new Date(), "EMPTY", "2"));
    }

    @Test
    void reverseSelectionSkipsNegativeCandidateAndPreservesReadSnapshot() {
        var service = new ConfirmOrderService();
        var carriages = mock(DailyTrainCarriageService.class);
        var seatService = mock(DailyTrainSeatService.class);
        ReflectionTestUtils.setField(service, "dailyTrainCarriageService", carriages);
        ReflectionTestUtils.setField(service, "dailyTrainSeatService", seatService);
        var carriage = new DailyTrainCarriage();
        carriage.setIndex(1);
        var seats = new ArrayList<DailyTrainSeat>();
        String[] columns = {"A", "B", "C", "D", "F"};
        for (int i = 0; i < 10; i++) {
            var seat = new DailyTrainSeat();
            seat.setId((long) i + 1);
            seat.setCarriageSeatIndex(i + 1);
            seat.setRow(i < 5 ? "01" : "02");
            seat.setCol(columns[i % 5]);
            seat.setSell("000");
            seats.add(seat);
        }
        when(carriages.selectBySeatType(any(), eq("G1001"), eq("2"))).thenReturn(List.of(carriage));
        when(seatService.selectByCarriage(any(), eq("G1001"), eq(1))).thenReturn(seats);
        var chosen = new ArrayList<DailyTrainSeat>();
        // F2 followed by A1 is a valid relative layout; F1 is an invalid first candidate, not an error.
        assertDoesNotThrow(() -> ReflectionTestUtils.invokeMethod(service, "getSeat", chosen, new Date(),
                "G1001", "2", "F", List.of(0, -9), 1, 3));
        assertEquals(2, chosen.size());
        assertEquals(10, chosen.get(0).getCarriageSeatIndex());
        assertEquals(1, chosen.get(1).getCarriageSeatIndex());
        assertTrue(seats.stream().allMatch(seat -> "000".equals(seat.getSell())), "Candidate scans must preserve the read snapshot");
        assertTrue(chosen.stream().allMatch(seat -> "011".equals(seat.getSell())));
    }

    @Test
    void reserveOnlyCompleteGroupsInPassengerOrderAndKeepAdjacentBookings() throws Exception {
        var service = new ConfirmOrderService();
        var orders = mock(ConfirmOrderMapper.class);
        var routes = mock(DailyTrainTicketService.class);
        var carriages = mock(DailyTrainCarriageService.class);
        var seats = mock(DailyTrainSeatService.class);
        var commit = mock(AfterConfirmOrderService.class);
        ReflectionTestUtils.setField(service, "confirmOrderMapper", orders);
        ReflectionTestUtils.setField(service, "dailyTrainTicketService", routes);
        ReflectionTestUtils.setField(service, "dailyTrainCarriageService", carriages);
        ReflectionTestUtils.setField(service, "dailyTrainSeatService", seats);
        ReflectionTestUtils.setField(service, "afterConfirmOrderService", commit);

        var order = new ConfirmOrder();
        order.setId(7L);
        order.setDate(new Date());
        order.setTrainCode("K7");
        order.setStart("甲"); order.setEnd("乙");
        order.setTickets("""
                [{"passengerId":91,"seatTypeCode":"5","seat":"B1"},
                 {"passengerId":18,"seatTypeCode":"5","seat":"A1"}]
                """);
        when(orders.claimForProcessing(eq(7L), any())).thenReturn(1);
        var route = new DailyTrainTicket();
        route.setStartIndex(2); route.setEndIndex(42); route.setYz(2);
        when(routes.selectByUnique(order.getDate(), "K7", "甲", "乙")).thenReturn(route);
        var carriage = new DailyTrainCarriage();
        carriage.setIndex(1);
        when(carriages.selectBySeatType(order.getDate(), "K7", "5")).thenReturn(List.of(carriage));
        // 第一排的第二位乘客冲突。第二排前后已有乘客，40 段长区间仍能精确填充。
        String free = "01" + "0".repeat(40) + "1";
        var snapshot = new ArrayList<DailyTrainSeat>();
        for (int i = 0; i < 10; i++) {
            var seat = new DailyTrainSeat();
            seat.setId(1L + i);
            seat.setCol("ABCDF".substring(i % 5, i % 5 + 1));
            seat.setSell(i == 0 ? "1".repeat(43) : free);
            snapshot.add(seat);
        }
        when(seats.selectByCarriage(order.getDate(), "K7", 1)).thenReturn(snapshot);
        ReflectionTestUtils.invokeMethod(service, "sell", order);
        verify(commit).afterDoConfirm(same(route), argThat(chosen ->
                        chosen.stream().map(DailyTrainSeat::getId).toList().equals(List.of(7L, 6L))
                        && chosen.stream().allMatch(s -> free.equals(s.getSellBeforeUpdate())
                                && ("0" + "1".repeat(42)).equals(s.getSell()))),
                argThat(tickets -> tickets.get(0).getPassengerId() == 91 && tickets.get(1).getPassengerId() == 18),
                same(order));
        assertEquals(0, route.getYz());
        assertTrue(snapshot.stream().allMatch(s -> s.getSellBeforeUpdate() == null));
        assertEquals(free, snapshot.get(6).getSell());

        // 总库存仍有两张，但没有相邻组合，不能带着半组乘客进入提交。
        route.setYz(2);
        snapshot.get(5).setSell("1".repeat(43));
        var error = assertThrows(BusinessException.class, () -> ReflectionTestUtils.invokeMethod(service, "sell", order));
        assertEquals(BusinessExceptionEnum.CONFIRM_ORDER_TICKET_COUNT_ERROR, error.getE());
        verifyNoMoreInteractions(commit);
    }
}
