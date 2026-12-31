package com.wei.xin12306.business.service.journey;

import com.wei.xin12306.business.controller.JourneyController;
import com.wei.xin12306.business.req.JourneyQueryReq;
import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.math.BigDecimal;
import java.time.*;
import java.util.*;
import java.util.concurrent.Callable;
import java.util.concurrent.Executors;

import static com.wei.xin12306.business.service.journey.JourneyModel.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/** API 边界与并发售罄后的补搜回归，使用模拟仓储，不修改真实业务库存。 */
class JourneyQueryServiceTest {
    @Test
    void rejectsInvalidEnumsPassengerCountsAndMissingStationsBeforeSearching() throws Exception {
        var service = mock(JourneyQueryService.class);
        var mvc = MockMvcBuilders.standaloneSetup(new JourneyController(service)).build();
        mvc.perform(get("/journey/query").param("date", "2027-01-01").param("start", "A").param("end", "B")
                .param("trainCategory", "INVALID")).andExpect(status().isBadRequest());
        mvc.perform(get("/journey/query").param("date", "2027-01-01").param("start", "A").param("end", "B")
                .param("passengers", "6")).andExpect(status().isBadRequest());
        mvc.perform(get("/journey/query").param("date", "2027-01-01").param("start", "A"))
                .andExpect(status().isBadRequest());
        verifyNoInteractions(service);
    }

    @Test
    void soldOutFastRouteTriggersFreshSearchAndReturnsSlowerAvailableAlternative() {
        var index = mock(TimetableIndexService.class);
        var repository = mock(JourneyRepository.class);
        var service = new JourneyQueryService(index, new CsaJourneyPlanner(20), repository, 3);
        LocalDate day = LocalDate.now(ZoneId.of("Asia/Shanghai")).plusDays(1);
        long base = JourneyRepository.minute(day, LocalTime.MIN);
        var oldTicket = new Ticket(1, day + "/G1", day, "G1", "G", "A", "B", 1, 2,
                base + 480, base + 540, List.of(new Offer("2", "Seat", 1, BigDecimal.TEN)));
        var alternative = new Ticket(2, day + "/G2", day, "G2", "G", "A", "B", 1, 2,
                base + 500, base + 600, List.of(new Offer("2", "Seat", 1, BigDecimal.TEN)));
        when(index.snapshot()).thenReturn(new Snapshot(1, Instant.now(), List.of(oldTicket)));
        when(index.refresh()).thenReturn(new Snapshot(2, Instant.now(), List.of(alternative)));
        when(repository.verify(anyCollection())).thenAnswer(invocation -> {
            Collection<Ticket> tickets = invocation.getArgument(0);
            return tickets.stream().anyMatch(t -> t.id() == 2) ? Map.of(2L, alternative) : Map.of();
        });
        var request = new JourneyQueryReq();
        request.setDate(day);
        request.setStart("A");
        request.setEnd("B");
        var result = service.query(request);
        assertEquals("G2", result.items().get(0).legs().get(0).trainCode());
        assertEquals(day.toString(), result.items().get(0).legs().get(0).runDate());
        verify(index).refresh();
        verify(repository, times(2)).verify(anyCollection());
    }

    @Test
    void sameCandidatesStillReadCurrentInventoryForEachRequestAndRebuildPrivateResponses() {
        var index = mock(TimetableIndexService.class);
        var repository = mock(JourneyRepository.class);
        var planner = spy(new CsaJourneyPlanner(20));
        var service = new JourneyQueryService(index, planner, repository, 3);
        var day = LocalDate.now(ZoneId.of("Asia/Shanghai")).plusDays(1);
        long start = JourneyRepository.minute(day, LocalTime.NOON);
        var original = new Ticket(1, "G1", day, "G1", "G", "A", "B", 1, 2, start, start + 60,
                List.of(new Offer("2", "Seat", 2, BigDecimal.TEN)));
        var oneLeft = new Ticket(1, "G1", day, "G1", "G", "A", "B", 1, 2, start, start + 60,
                List.of(new Offer("2", "Seat", 1, BigDecimal.TEN)));
        var snapshot = new Snapshot(1, Instant.now(), List.of(original));
        when(index.snapshot()).thenReturn(snapshot);
        when(repository.verify(anyCollection())).thenReturn(Map.of(1L, original)).thenReturn(Map.of(1L, oneLeft));
        var request = new JourneyQueryReq();
        request.setDate(day);
        request.setStart("A");
        request.setEnd("B");
        var first = service.query(request).items().get(0);
        request.setLimit(1);
        var next = service.query(request).items().get(0);
        assertNotSame(first.legs(), next.legs());
        assertEquals(2, first.legs().get(0).offers().get(0).remaining());
        assertEquals(1, next.legs().get(0).offers().get(0).remaining());
        verify(planner).search(eq(snapshot), any());
        verify(repository, times(2)).verify(anyCollection());

        // 人数变化需要新搜索；原快照仍有两张而实时仅余一张，触发刷新后不得复用旧候选。
        when(index.refresh()).thenReturn(new Snapshot(2, Instant.now(), List.of(oneLeft)));
        request.setPassengers(2);
        assertTrue(service.query(request).items().isEmpty());
        verify(planner, times(3)).search(any(), any());
        verify(index).refresh();
    }

    @Test
    void concurrentScansAreSharedButDifferentMinutesAndOversizeResultsAreNot() throws Exception {
        var snapshot = new Snapshot(1, Instant.now(), List.of());
        var planner = mock(CsaJourneyPlanner.class);
        var query = new Query("A", "B", 0, 1440, 4320, TrainCategory.ALL, SeatPolicy.SEATED_ONLY, 1);
        var pool = Executors.newFixedThreadPool(8);
        try {
            Callable<List<Path>> search = () -> snapshot.candidates(planner, query);
            for (var future : pool.invokeAll(Collections.nCopies(32, search))) {
                assertTrue(future.get().isEmpty());
            }
        } finally {
            pool.shutdownNow();
        }
        verify(planner).search(snapshot, query);

        // 64 条空结果会耗尽总预算。下一分钟的查询仍可执行，但不再保留。
        for (int minute = 1; minute <= 64; minute++) {
            var next = new Query("A", "B", minute, 1440, 4320, TrainCategory.ALL, SeatPolicy.SEATED_ONLY, 1);
            snapshot.candidates(planner, next);
            snapshot.candidates(planner, next);
        }
        verify(planner, times(66)).search(eq(snapshot), any());

        // 首次计算异常可重试；超大结果只返回，不被截断或带入下次请求。
        var fresh = new Snapshot(2, Instant.now(), List.of());
        var longPath = new Path(null, null, null, 0, 32_768, BigDecimal.TEN);
        when(planner.search(fresh, query)).thenThrow(new IllegalStateException()).thenReturn(List.of(longPath));
        assertThrows(IllegalStateException.class, () -> fresh.candidates(planner, query));
        assertEquals(List.of(longPath), fresh.candidates(planner, query));
        assertEquals(List.of(longPath), fresh.candidates(planner, query));
        verify(planner, times(3)).search(fresh, query);
    }
}
