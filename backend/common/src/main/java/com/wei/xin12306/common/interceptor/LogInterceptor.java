package com.wei.xin12306.common.interceptor;

import cn.hutool.core.util.RandomUtil;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.MDC;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.AsyncHandlerInterceptor;

/**
 * 日志拦截器
 */
@Component
public class LogInterceptor implements AsyncHandlerInterceptor {
    public static final String LOG_ID = "LOG_ID";
    private static final String REQUEST_ID = LogInterceptor.class.getName() + ".logId";

    public static String newLogId() {
        // 保留控制器传递到异步订单的流水号格式。
        return System.currentTimeMillis() + RandomUtil.randomString(5);
    }

    @Override
    public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler) throws Exception {
        // DeferredResult 重派发会重新执行 preHandle，沿用请求属性中的原号，不从客户端头取值。
        String id = (String) request.getAttribute(REQUEST_ID);
        if (id == null) {
            id = newLogId();
            request.setAttribute(REQUEST_ID, id);
        }
        MDC.put(LOG_ID, id);
        return true;
    }

    @Override
    public void afterConcurrentHandlingStarted(HttpServletRequest request, HttpServletResponse response, Object handler) {
        // 原线程可能立刻处理其他请求，不能等异步请求最终完成才释放。
        MDC.remove(LOG_ID);
    }

    @Override
    public void afterCompletion(HttpServletRequest request, HttpServletResponse response, Object handler, Exception ex) {
        MDC.remove(LOG_ID);
    }
}
