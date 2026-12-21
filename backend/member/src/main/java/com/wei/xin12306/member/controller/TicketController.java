package com.wei.xin12306.member.controller;

import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.member.req.TicketQueryReq;
import com.wei.xin12306.member.resp.TicketQueryResp;
import com.wei.xin12306.member.service.TicketService;
import jakarta.annotation.Resource;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/ticket")
public class TicketController {
    @Resource
    private TicketService ticketService;

    @GetMapping("/query-list")
    public CommonResp<PageResp<TicketQueryResp>> query(@Valid TicketQueryReq req) {
        return new CommonResp<>(ticketService.queryList(req));
    }
}
