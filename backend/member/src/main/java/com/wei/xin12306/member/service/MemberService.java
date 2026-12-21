package com.wei.xin12306.member.service;

import com.wei.xin12306.member.entity.Member;
import com.baomidou.mybatisplus.extension.service.IService;
import com.wei.xin12306.member.req.MemberRegisterReq;
import com.wei.xin12306.member.req.MemberLoginReq;
import com.wei.xin12306.member.req.MemberSendCodeReq;
import com.wei.xin12306.common.resp.MemberLoginResp;

/**
* @author wjx
* @description 针对表【member(会员)】的数据库操作Service
* @createDate 2024-05-11 11:03:11
*/
public interface MemberService extends IService<Member> {

    Integer countMember();

    Integer register(MemberRegisterReq req);

    void sendCode(MemberSendCodeReq req);

    MemberLoginResp login(MemberLoginReq req);
}
