package com.wei.xin12306.member.mapper;

import com.wei.xin12306.member.entity.Member;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;

/**
* @author wjx
* @description 针对表【member(会员)】的数据库操作Mapper
* @createDate 2024-05-11 11:03:11
* @Entity com.wei.xin12306.member.entity.Member
*/
public interface MemberMapper extends BaseMapper<Member> {
    int countMember();
}




