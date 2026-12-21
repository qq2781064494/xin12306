package com.wei.xin12306.member.controller;

import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.member.req.MemberRegisterReq;
import com.wei.xin12306.member.service.MemberService;
import jakarta.validation.Valid;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.RequestBody;

/**
 * @author wjx
 * @ClassName MemberController
 * @description:
 * @date 2024-12-15 20:22
 * @version: 1.0
 */
@RestController
@RequestMapping("member")
public class MemberController {
    @Autowired
    private MemberService memberService;

    @GetMapping("count")
    public CommonResp<Integer> countMember(){
        return CommonResp.success(memberService.countMember());
    }

    @PostMapping("register")
    public CommonResp<Integer> register(@Valid MemberRegisterReq memberRegisterReq){
        return CommonResp.success(memberService.register(memberRegisterReq));

    }

    @PostMapping("send-code")
    public CommonResp<Object> sendCode(@Valid @RequestBody com.wei.xin12306.member.req.MemberSendCodeReq req) {
        memberService.sendCode(req);
        return new CommonResp<>();
    }

    @PostMapping("login")
    public CommonResp<com.wei.xin12306.common.resp.MemberLoginResp> login(
            @Valid @RequestBody com.wei.xin12306.member.req.MemberLoginReq req) {
        return new CommonResp<>(memberService.login(req));
    }
}
