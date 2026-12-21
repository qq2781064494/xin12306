package com.wei.xin12306.business.service;

import com.wei.xin12306.business.domain.DailyTrainCarriage;
import com.wei.xin12306.business.domain.DailyTrainSeat;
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
}
