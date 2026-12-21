package com.wei.xin12306.business.controller;

import com.wei.xin12306.business.req.JourneyQueryReq;
import com.wei.xin12306.business.resp.JourneyQueryResp;
import com.wei.xin12306.business.service.journey.JourneyQueryService;
import com.wei.xin12306.common.resp.CommonResp;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.*;

/** 与现有单程余票接口分开返回行程对象，避免破坏原有预订参数约定。 */
@RestController
@RequestMapping("/journey")
public class JourneyController {
    private final JourneyQueryService service;
    public JourneyController(JourneyQueryService service) { this.service = service; }

    @GetMapping("/query")
    public CommonResp<JourneyQueryResp> query(@Valid JourneyQueryReq request) {
        return new CommonResp<>(service.query(request));
    }
}
