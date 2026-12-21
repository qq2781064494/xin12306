package com.wei.xin12306.member.controller;

import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.member.req.PassengerQueryReq;
import com.wei.xin12306.member.req.PassengerSaveReq;
import com.wei.xin12306.member.resp.PassengerQueryResp;
import com.wei.xin12306.member.service.PassengerService;
import jakarta.annotation.Resource;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.*;

import java.util.List;

@RestController
@RequestMapping("/passenger")
public class PassengerController {
    @Resource
    private PassengerService passengerService;

    @PostMapping("/save")
    public CommonResp<Object> save(@Valid @RequestBody PassengerSaveReq req) {
        passengerService.save(req);
        return new CommonResp<>();
    }

    @GetMapping("/query-list")
    public CommonResp<PageResp<PassengerQueryResp>> queryList(@Valid PassengerQueryReq req) {
        return new CommonResp<>(passengerService.queryList(req));
    }

    @GetMapping("/query-mine")
    public CommonResp<List<PassengerQueryResp>> queryMine() {
        return new CommonResp<>(passengerService.queryMine());
    }

    @DeleteMapping("/delete/{id}")
    public CommonResp<Object> delete(@PathVariable Long id) {
        passengerService.delete(id);
        return new CommonResp<>();
    }

    @GetMapping("/init")
    public CommonResp<Object> init() {
        passengerService.init();
        return new CommonResp<>();
    }
}
