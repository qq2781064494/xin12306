package com.wei.xin12306.common.interceptor;

import cn.hutool.jwt.JWTPayload;
import cn.hutool.jwt.JWTUtil;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.util.JwtUtil;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.test.util.ReflectionTestUtils;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;

class MemberInterceptorTest {
    private final MemberInterceptor interceptor = new MemberInterceptor();
    private final byte[] original = (byte[]) ReflectionTestUtils.getField(JwtUtil.class, "configuredKey");

    @AfterEach void cleanup() {
        // 恢复本进程的启动配置，避免用例执行顺序影响其他认证测试。
        ReflectionTestUtils.setField(JwtUtil.class, "configuredKey", original);
        LoginMemberContext.remove();
    }

    private int visit(String token) throws Exception {
        var request = new MockHttpServletRequest();
        request.setServletPath("/ticket/query-list");
        request.addHeader("token", token);
        var response = new MockHttpServletResponse();
        boolean accepted = interceptor.preHandle(request, response, new Object());
        assertEquals(accepted, response.getStatus() == 200);
        return response.getStatus();
    }

    @Test void successiveRequestsUseTheirOwnValidatedIdentity() throws Exception {
        JwtUtil.configure(UUID.randomUUID().toString());
        for (long id : new long[]{101, 202}) {
            String token = JwtUtil.createToken(id, "member-" + id);
            assertEquals(200, visit(token));
            assertEquals(id, LoginMemberContext.getId());
            assertEquals("member-" + id, LoginMemberContext.getMember().getMobile());
            assertEquals(JwtUtil.getJSONObject(token), JwtUtil.verifiedPayload(token));
        }
        assertEquals(401, visit("malformed"));
        assertNull(LoginMemberContext.getMember());
    }

    @Test void validateAgainOnEveryRequestIncludingTimeBoundsAndKeyChange() throws Exception {
        String key = UUID.randomUUID().toString();
        JwtUtil.configure(key);
        String token = JwtUtil.createToken(101L, "one");
        long now = Instant.now().getEpochSecond();
        // 使用正常签发的测试数据，分别覆盖已过期和还未生效两种情况。
        for (var bound : Map.of(JWTPayload.EXPIRES_AT, now - 60, JWTPayload.NOT_BEFORE, now + 60).entrySet()) {
            assertEquals(200, visit(token));
            var invalid = JWTUtil.createToken(Map.of("id", 101L, bound.getKey(), bound.getValue()),
                    key.getBytes(StandardCharsets.UTF_8));
            assertFalse(JwtUtil.validate(invalid));
            assertEquals(401, visit(invalid));
            assertNull(LoginMemberContext.getMember());
        }
        assertEquals(200, visit(token));
        JwtUtil.configure(UUID.randomUUID().toString());
        assertEquals(401, visit(token));
        assertNull(LoginMemberContext.getMember());
    }
}
