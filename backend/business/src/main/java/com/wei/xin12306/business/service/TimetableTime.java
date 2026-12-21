package com.wei.xin12306.business.service;

import com.wei.xin12306.business.domain.TrainStation;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.Date;
import java.util.List;

/** Railway dates are civil dates in China; elapsed journeys can span more than one midnight. */
public final class TimetableTime {
    public static final ZoneId ZONE = ZoneId.of("Asia/Shanghai");

    private TimetableTime() { }

    public static LocalDate localDate(Date date) {
        return java.time.Instant.ofEpochMilli(date.getTime()).atZone(ZONE).toLocalDate();
    }

    public static Date date(LocalDate date) {
        return Date.from(date.atStartOfDay(ZONE).toInstant());
    }

    public static Date atDay(Date runDate, Integer offset) {
        if (offset == null || offset < 0 || offset > 14) {
            throw new IllegalArgumentException("跨天天数必须在0至14之间");
        }
        return date(localDate(runDate).plusDays(offset));
    }

    public static long minute(Date clock, Integer offset) {
        if (clock == null || offset == null || offset < 0 || offset > 14) {
            throw new IllegalArgumentException("缺少有效的时刻或跨天天数");
        }
        var time = java.time.Instant.ofEpochMilli(clock.getTime()).atZone(ZONE).toLocalTime();
        return offset * 1440L + time.getHour() * 60L + time.getMinute();
    }

    public static long runningMinutes(TrainStation previous, TrainStation next) {
        return minute(next.getInTime(), next.getArrivalDayOffset())
                - minute(previous.getOutTime(), previous.getDepartureDayOffset());
    }

    public static void validate(List<TrainStation> stops) {
        if (stops.size() < 2 || stops.size() > 512) {
            throw new IllegalArgumentException("车次必须有2至512个经停站");
        }
        long previous = -1;
        for (int i = 0; i < stops.size(); i++) {
            var stop = stops.get(i);
            if (stop.getIndex() == null || stop.getIndex() != i + 1) {
                throw new IllegalArgumentException("站序必须从1开始连续递增");
            }
            if (i > 0) {
                long arrival = minute(stop.getInTime(), stop.getArrivalDayOffset());
                if (arrival < previous) { throw new IllegalArgumentException("到达时刻早于上一站出发时刻"); }
                previous = arrival;
            }
            if (i < stops.size() - 1) {
                long departure = minute(stop.getOutTime(), stop.getDepartureDayOffset());
                if ((i == 0 && stop.getDepartureDayOffset() != 0) || departure < previous) {
                    throw new IllegalArgumentException("始发日或停站时间不合法");
                }
                previous = departure;
            }
        }
    }
}
