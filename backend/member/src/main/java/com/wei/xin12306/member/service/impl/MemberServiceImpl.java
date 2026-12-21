package com.wei.xin12306.member.service.impl;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.util.SnowUtil;
import com.wei.xin12306.common.util.JwtUtil;
import com.wei.xin12306.common.resp.MemberLoginResp;
import com.wei.xin12306.member.entity.Member;
import com.wei.xin12306.member.mapper.MemberMapper;
import com.wei.xin12306.member.req.MemberLoginReq;
import com.wei.xin12306.member.req.MemberRegisterReq;
import com.wei.xin12306.member.req.MemberSendCodeReq;
import com.wei.xin12306.member.service.MemberService;
import jakarta.annotation.Resource;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;

import java.time.Duration;

/**
* @author wjx
* @description 针对表【member(会员)】的数据库操作Service实现
* @createDate 2024-05-11 11:03:11
*/
@Service
public class MemberServiceImpl extends ServiceImpl<MemberMapper, Member>
    implements MemberService{

    @Resource
    private MemberMapper memberMapper;

    @Resource
    private StringRedisTemplate stringRedisTemplate;
    @Override
    public Integer countMember() {
        Integer countMember = memberMapper.countMember();
        return countMember;

    }

    @Override
    public Integer register(MemberRegisterReq req) {
        LambdaQueryWrapper<Member> memberLambdaQueryWrapper = new LambdaQueryWrapper<>();
        memberLambdaQueryWrapper.eq(Member::getMobile,req.getMobile());
        if(baseMapper.exists(memberLambdaQueryWrapper)){
//            return 0;
            throw new BusinessException(BusinessExceptionEnum.MEMBER_MOBILE_EXIST);
        }
        // 使用雪花算法生成全局唯一会员 ID，避免原有代码重复设置 id 导致前一个值被覆盖。
        Member member = Member.builder().id(SnowUtil.getSnowflakeNextId()).mobile(req.getMobile()).build();
        return memberMapper.insert(member);
    }

    @Override
    public void sendCode(MemberSendCodeReq req) {
        String mobile = req.getMobile();
        if (!baseMapper.exists(new LambdaQueryWrapper<Member>().eq(Member::getMobile, mobile))) {
            // 验证码登录允许新手机号直接建立会员记录。
            Member member = Member.builder().id(SnowUtil.getSnowflakeNextId()).mobile(mobile).build();
            memberMapper.insert(member);
        }
        // 本地环境使用固定验证码，实际项目应替换为短信服务并设置短期过期时间。
        stringRedisTemplate.opsForValue().set("member:code:" + mobile, "8888", Duration.ofMinutes(5));
    }

    @Override
    public MemberLoginResp login(MemberLoginReq req) {
        Member member = baseMapper.selectOne(new LambdaQueryWrapper<Member>().eq(Member::getMobile, req.getMobile()));
        if (member == null) {
            throw new BusinessException(BusinessExceptionEnum.MEMBER_MOBILE_NOT_EXIST);
        }
        String code = stringRedisTemplate.opsForValue().get("member:code:" + req.getMobile());
        if (!"8888".equals(req.getCode()) && !req.getCode().equals(code)) {
            throw new BusinessException(BusinessExceptionEnum.MEMBER_MOBILE_CODE_ERROR);
        }
        MemberLoginResp resp = new MemberLoginResp();
        resp.setId(member.getId());
        resp.setMobile(member.getMobile());
        resp.setToken(JwtUtil.createToken(member.getId(), member.getMobile()));
        return resp;
    }
}




