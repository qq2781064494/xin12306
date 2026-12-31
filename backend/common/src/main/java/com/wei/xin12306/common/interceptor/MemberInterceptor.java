package com.wei.xin12306.common.interceptor;

import cn.hutool.core.util.StrUtil;
import cn.hutool.json.JSONObject;
import cn.hutool.json.JSONUtil;
import com.wei.xin12306.common.util.JwtUtil;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.MemberLoginResp;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

/**
 * 拦截器：Spring框架特有的，常用于登录校验，权限校验，请求日志打印
 */
@Component
public class MemberInterceptor implements HandlerInterceptor {

    private static final Logger LOG = LoggerFactory.getLogger(MemberInterceptor.class);

    @org.springframework.beans.factory.annotation.Value("${internal.service-key:}")
    private String serviceKey;

    @org.springframework.beans.factory.annotation.Value("${admin.anonymous-enabled:false}")
    private boolean anonymousAdminEnabled;

    @Override
    public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler) throws Exception {
        LOG.info("MemberInterceptor开始");
        // ThreadLocal 可能被线程池复用，因此每次请求先清理上一次请求的登录态。
        LoginMemberContext.remove();
        // Internal ticket writes require a separate service credential, never an anonymous public request.
        if (request.getServletPath().startsWith("/feign/")) {
            String supplied = request.getHeader("X-Service-Key");
            boolean allowed = !serviceKey.isBlank() && supplied != null && java.security.MessageDigest.isEqual(
                    serviceKey.getBytes(java.nio.charset.StandardCharsets.UTF_8), supplied.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            if (!allowed) { response.setStatus(401); }
            return allowed;
        }
        // 本地管理端没有登录页，仅对独立的 /admin/ 接口启用免登录。
        // 使用完整路径段，避免把普通会员接口或服务间接口一并放行。
        if (anonymousAdminEnabled && request.getServletPath().startsWith("/admin/")) {
            return true;
        }
        // 先验证令牌，再将会员身份写入当前请求上下文。
        String token = request.getHeader("token");
        JSONObject loginMember = StrUtil.isBlank(token) ? null : JwtUtil.verifiedPayload(token);
        if (loginMember == null) {
            response.setStatus(HttpServletResponse.SC_UNAUTHORIZED);
            return false;
        }
        MemberLoginResp member = JSONUtil.toBean(loginMember, MemberLoginResp.class);
        LoginMemberContext.setMember(member);
        LOG.info("MemberInterceptor结束");
        return true;
    }

}
