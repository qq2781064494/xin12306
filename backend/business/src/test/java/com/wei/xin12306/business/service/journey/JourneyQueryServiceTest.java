package com.wei.xin12306.business.service.journey;

import com.wei.xin12306.business.controller.JourneyController;
import com.wei.xin12306.business.req.JourneyQueryReq;
import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.math.BigDecimal;
import java.time.*;
import java.util.*;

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
}
