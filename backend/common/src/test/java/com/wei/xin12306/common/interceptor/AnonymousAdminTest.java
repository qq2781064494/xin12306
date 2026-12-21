package com.wei.xin12306.common.interceptor;

import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.MemberLoginResp;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.test.util.ReflectionTestUtils;
import static org.junit.jupiter.api.Assertions.*;

/** 验证本地后台免登录只适用于明确的管理路径，不依赖测试JWT或虚构会员身份。 */
class AnonymousAdminTest {
    private final MemberInterceptor interceptor = new MemberInterceptor();

    private MockHttpServletRequest request(String path) {
        var request = new MockHttpServletRequest();
        request.setServletPath(path);
        ReflectionTestUtils.setField(interceptor, "serviceKey", "test-service-key");
        return request;
    }

    @AfterEach
    void clearContext() { LoginMemberContext.remove(); }

    @ParameterizedTest
    @ValueSource(strings = {"/admin/train/query-list", "/admin/train/save", "/admin/train/delete/1",
            "/admin/station/query-all", "/admin/train-station/save", "/admin/ticket/query-list"})
    void configuredAdminRequestsDoNotRequireLogin(String path) throws Exception {
        ReflectionTestUtils.setField(interceptor, "anonymousAdminEnabled", true);
        var response = new MockHttpServletResponse();
        assertTrue(interceptor.preHandle(request(path), response, new Object()));
        assertEquals(200, response.getStatus());
        assertNull(LoginMemberContext.getMember());
    }

    @ParameterizedTest
    @ValueSource(strings = {"/passenger/query-mine", "/ticket/query-list", "/confirm-order/do",
            "/administrator/train", "/train/admin/query-list", "/feign/ticket/batch", "/feign/admin/query-list"})
    void nonAdminRequestsStillRequireTheirOwnCredentials(String path) throws Exception {
        ReflectionTestUtils.setField(interceptor, "anonymousAdminEnabled", true);
        var response = new MockHttpServletResponse();
        assertFalse(interceptor.preHandle(request(path), response, new Object()));
        assertEquals(401, response.getStatus());
    }

    @Test
    void disabledFlagRequiresLoginForAdminAsWell() throws Exception {
        var response = new MockHttpServletResponse();
        assertFalse(interceptor.preHandle(request("/admin/train/query-list"), response, new Object()));
        assertEquals(401, response.getStatus());
    }

    @Test
    void anonymousAdminDoesNotInheritAReusedThreadsMemberOrAnExpiredClientToken() throws Exception {
        ReflectionTestUtils.setField(interceptor, "anonymousAdminEnabled", true);
        var previous = new MemberLoginResp();
        previous.setId(123L);
        LoginMemberContext.setMember(previous);
        var request = request("/admin/train/query-list");
        request.addHeader("token", "expired-client-token");
        assertTrue(interceptor.preHandle(request, new MockHttpServletResponse(), new Object()));
        assertNull(LoginMemberContext.getMember());
    }
}
