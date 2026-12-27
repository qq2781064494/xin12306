package com.wei.xin12306.business.controller;

import com.wei.xin12306.business.service.RailAvailabilityService;
import com.wei.xin12306.common.resp.CommonResp;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.*;

import java.util.List;

/** 会员侧只读查询。仅接收公开区间、席别和人数，不接收会员号、订单、价格或座位位图。 */
@RestController
@RequestMapping("/rail-availability")
public class RailAvailabilityController {
    private final RailAvailabilityService service;

    public RailAvailabilityController(RailAvailabilityService service) { this.service = service; }

    @GetMapping("/window")
    public CommonResp<RailAvailabilityService.Window> window(@Valid RailAvailabilityService.WindowQuery query) {
        return new CommonResp<>(service.window(query));
    }

    @PostMapping("/check")
    public CommonResp<List<RailAvailabilityService.Result>> check(@Valid @RequestBody RailAvailabilityService.Check request) {
        return new CommonResp<>(service.check(request));
    }

    @GetMapping("/seat-options")
    public CommonResp<RailAvailabilityService.SeatOptions> seatOptions(@Valid RailAvailabilityService.Demand demand) {
        return new CommonResp<>(service.seatOptions(demand));
    }
}
