package com.wei.xin12306.business.service;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import com.wei.xin12306.business.domain.DailyTrainCarriage;
import com.wei.xin12306.business.domain.DailyTrainSeat;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

/** 用 -Dtest=SeatSelectionBenchmark 显式运行；只比较相对选座计算，不含数据库、日志和出票。 */
class SeatSelectionBenchmark {
    private volatile List<DailyTrainSeat> result;

    @Test
    void twoAdjacentSeats() throws Exception {
        var logger = (Logger) LoggerFactory.getLogger(ConfirmOrderService.class);
        var level = logger.getLevel();
        try {
            logger.setLevel(Level.OFF);
            // 默认模拟二等座 8 排；另测自定义 20 排。A 列空闲，B 列决定组合能否成功。
            for (int rows : List.of(8, 20)) {
                for (int free : List.of(0, rows - 1, -1)) { measure(rows, free); }
            }
        } finally {
            logger.setLevel(level);
        }
    }

    private void measure(int rows, int free) throws Exception {
        var service = new ConfirmOrderService();
        var date = new Date(0);
        var carriage = new DailyTrainCarriage();
        carriage.setIndex(1);
        var seats = new ArrayList<DailyTrainSeat>();
        for (int i = 0; i < rows * 5; i++) {
            var seat = new DailyTrainSeat();
            seat.setId((long) i + 1);
            seat.setDate(date);
            seat.setTrainCode("G1001");
            seat.setCarriageIndex(1);
            seat.setSeatType("2");
            seat.setRow(String.format("%02d", 1 + i / 5));
            seat.setCarriageSeatIndex(i + 1);
            seat.setCol("ABCDF".substring(i % 5, i % 5 + 1));
            seat.setSell(i % 5 == 1 && i / 5 != free ? "0100" : "0001");
            seats.add(seat);
        }
        ReflectionTestUtils.setField(service, "dailyTrainCarriageService", new DailyTrainCarriageService() {
            @Override public List<DailyTrainCarriage> selectBySeatType(Date day, String train, String type) {
                return List.of(carriage);
            }
        });
        ReflectionTestUtils.setField(service, "dailyTrainSeatService", new DailyTrainSeatService() {
            @Override public List<DailyTrainSeat> selectByCarriage(Date day, String train, Integer index) {
                return seats;
            }
        });
        // 两版复用相同方法入口和输入；按批计时，发布结果以防 JIT 消除整次选座。
        var select = ConfirmOrderService.class.getDeclaredMethod("getSeat", List.class, Date.class,
                String.class, String.class, String.class, List.class, Integer.class, Integer.class);
        select.setAccessible(true);
        var offsets = List.of(0, 1);
        long[] samples = new long[15];
        int calls = 2_000;
        for (int round = -20; round < samples.length; round++) {
            long start = System.nanoTime();
            for (int call = 0; call < calls; call++) {
                var chosen = new ArrayList<DailyTrainSeat>();
                select.invoke(service, chosen, date, "G1001", "2", "A", offsets, 1, 3);
                result = chosen;
            }
            if (round >= 0) { samples[round] = (System.nanoTime() - start) / calls; }
            assertEquals(free < 0 ? List.of() : List.of(5L * free + 1, 5L * free + 2),
                    result.stream().map(DailyTrainSeat::getId).toList());
        }
        Arrays.sort(samples);
        System.out.printf("rows=%d freeRow=%d median=%d ns/call%n", rows, free, samples[samples.length / 2]);
    }
}
