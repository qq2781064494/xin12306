package com.wei.xin12306.member.service;

import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.member.entity.Member;
import com.wei.xin12306.member.mapper.MemberMapper;
import com.wei.xin12306.member.req.MemberLoginReq;
import com.wei.xin12306.member.req.MemberRegisterReq;
import com.wei.xin12306.member.service.impl.MemberServiceImpl;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.test.util.ReflectionTestUtils;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

/** 会员规则只使用受控 Mapper，普通 Maven 测试不得扫描或删除开发库中的会员。 */
class MemberServiceIsolationTest {
    private MemberServiceImpl service;
    private MemberMapper mapper;
    private StringRedisTemplate redis;

    @BeforeEach
    void prepare() {
        mapper = mock(MemberMapper.class);
        redis = mock(StringRedisTemplate.class);
        service = new MemberServiceImpl();
        ReflectionTestUtils.setField(service, "baseMapper", mapper);
        ReflectionTestUtils.setField(service, "memberMapper", mapper);
        ReflectionTestUtils.setField(service, "stringRedisTemplate", redis);
    }

    @Test
    void unknownMemberCannotLoginOrReadVerificationCodes() {
        var request = new MemberLoginReq();
        request.setMobile("19900009901");
        request.setCode("8888");
        var failure = assertThrows(BusinessException.class, () -> service.login(request));
        assertEquals(BusinessExceptionEnum.MEMBER_MOBILE_NOT_EXIST, failure.getE());
        verifyNoInteractions(redis);
        verify(mapper, never()).insert(any(Member.class));
    }

    @Test
    void duplicateMobileIsRejectedBeforeWritingAMember() {
        when(mapper.exists(any())).thenReturn(true);
        var request = new MemberRegisterReq();
        request.setMobile("19900009901");
        var failure = assertThrows(BusinessException.class, () -> service.register(request));
        assertEquals(BusinessExceptionEnum.MEMBER_MOBILE_EXIST, failure.getE());
        verify(mapper, never()).insert(any(Member.class));
        verifyNoInteractions(redis);
    }
}
