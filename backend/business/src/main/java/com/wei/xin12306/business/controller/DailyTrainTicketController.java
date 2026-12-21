package com.wei.xin12306.business.controller;

import com.wei.xin12306.business.req.DailyTrainTicketQueryReq;
import com.wei.xin12306.business.resp.DailyTrainTicketQueryResp;
import com.wei.xin12306.business.service.DailyTrainTicketService;
import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.resp.PageResp;
import jakarta.annotation.Resource;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/daily-train-ticket")
public class DailyTrainTicketController {

    @Resource
    private DailyTrainTicketService dailyTrainTicketService;

    @GetMapping("/query-list")
    public CommonResp<PageResp<DailyTrainTicketQueryResp>> queryList(@Valid DailyTrainTicketQueryReq req) {
        PageResp<DailyTrainTicketQueryResp> list = dailyTrainTicketService.queryForTravelDate(req);
        return new CommonResp<>(list);
    }

}
