package com.wei.xin12306.business.service;

import com.wei.xin12306.business.domain.Train;
import com.wei.xin12306.business.domain.TrainCarriage;
import com.wei.xin12306.business.mapper.TrainCarriageMapper;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.test.util.ReflectionTestUtils;
import java.util.List;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

/** 日批默认模拟编组应可直接生成库存，同时保留已录入的自定义编组。 */
class SimulatedCarriageTest {
    @Test
    void completeHighSpeedTemplateReceivesFortySecondClassAndSixteenFirstClassSeats() {
        var mapper = mock(TrainCarriageMapper.class);
        var service = new TrainCarriageService();
        ReflectionTestUtils.setField(service, "trainCarriageMapper", mapper);
        when(mapper.selectByExample(any())).thenReturn(List.of());
        var train = new Train();
        train.setCode("C1001");
        train.setType("C");
        service.ensureSimulatedCarriages(train);
        var saved = ArgumentCaptor.forClass(TrainCarriage.class);
        verify(mapper, times(2)).insert(saved.capture());
        assertEquals(List.of("2", "1"), saved.getAllValues().stream().map(TrainCarriage::getSeatType).toList());
        assertEquals(List.of(40, 16), saved.getAllValues().stream().map(TrainCarriage::getSeatCount).toList());
    }

    @Test
    void existingCustomCarriagesAreUsedAsConfigured() {
        var mapper = mock(TrainCarriageMapper.class);
        var service = new TrainCarriageService();
        ReflectionTestUtils.setField(service, "trainCarriageMapper", mapper);
        when(mapper.selectByExample(any())).thenReturn(List.of(new TrainCarriage()));
        var train = new Train();
        train.setCode("G1");
        train.setType("G");
        service.ensureSimulatedCarriages(train);
        verify(mapper, never()).insert(any());
    }
}
