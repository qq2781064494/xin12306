package com.wei.xin12306.member.controller.admin;

import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.member.req.TicketQueryReq;
import com.wei.xin12306.member.resp.TicketQueryResp;
import com.wei.xin12306.member.service.TicketService;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** 管理页面使用独立入口查询车票，免登录时也不创建虚假的会员上下文。 */
@RestController
@RequestMapping("/admin/ticket")
public class TicketAdminController {
    private final TicketService ticketService;

    public TicketAdminController(TicketService ticketService) {
        this.ticketService = ticketService;
    }

    @GetMapping("/query-list")
    public CommonResp<PageResp<TicketQueryResp>> queryList(@Valid TicketQueryReq req) {
        return new CommonResp<>(ticketService.queryAdminList(req));
    }
}
