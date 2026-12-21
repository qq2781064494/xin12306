package com.wei.xin12306.business.req;

import com.wei.xin12306.business.service.journey.JourneyModel.SeatPolicy;
import com.wei.xin12306.business.service.journey.JourneyModel.TrainCategory;
import jakarta.validation.constraints.*;
import lombok.Data;
import org.springframework.format.annotation.DateTimeFormat;

import java.time.LocalDate;

/** 日期指旅客首程实际上车日，列车始发日由索引自动解析。 */
@Data
public class JourneyQueryReq {
    @NotNull @DateTimeFormat(iso = DateTimeFormat.ISO.DATE)
    private LocalDate date;
    @NotBlank @Size(max = 20)
    private String start;
    @NotBlank @Size(max = 20)
    private String end;
    @NotNull
    private TrainCategory trainCategory = TrainCategory.ALL;
    @NotNull
    private SeatPolicy seatPolicy = SeatPolicy.SEATED_ONLY;
    @Min(1) @Max(5)
    private int passengers = 1;
    @Min(1) @Max(50)
    private int limit = 20;
}
