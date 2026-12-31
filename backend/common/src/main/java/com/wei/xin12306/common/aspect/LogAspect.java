package com.wei.xin12306.common.aspect;

import com.alibaba.fastjson.JSONObject;
import com.alibaba.fastjson.serializer.PropertyPreFilter;
import com.wei.xin12306.common.interceptor.LogInterceptor;
import jakarta.servlet.ServletRequest;
import jakarta.servlet.ServletResponse;
import jakarta.servlet.http.HttpServletRequest;
import org.aspectj.lang.JoinPoint;
import org.aspectj.lang.ProceedingJoinPoint;
import org.aspectj.lang.Signature;
import org.aspectj.lang.annotation.Around;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Pointcut;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.stereotype.Component;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;
import org.springframework.web.multipart.MultipartFile;

@Aspect
@Component
public class LogAspect {
    public LogAspect() {
        System.out.println("Common LogAspect");
    }

    private final static Logger LOG = LoggerFactory.getLogger(LogAspect.class);
    // 过滤器初始化后只读，规则覆盖请求和响应中的嵌套对象，不改动原始返回值。
    private static final PropertyPreFilter LOG_FIELDS =
            (serializer, object, name) -> !"token".equals(name) && !"password".equals(name);

    /**
     * 定义一个切点
     */
    @Pointcut("execution(public * com.wei..*Controller.*(..))")
    public void controllerPointcut() {
    }

    public void doBefore(JoinPoint joinPoint) {
        // 在读取请求参数前判断，避免关闭 INFO 时仍遍历入参、文件和敏感字段。
        if (!LOG.isInfoEnabled() || !(RequestContextHolder.getRequestAttributes() instanceof ServletRequestAttributes attributes)) {
            return;
        }
        HttpServletRequest request = attributes.getRequest();
        Signature signature = joinPoint.getSignature();
        String name = signature.getName();

        // 打印请求信息
        LOG.info("------------- 开始 -------------");
        LOG.info("请求地址: {} {}", request.getRequestURL().toString(), request.getMethod());
        LOG.info("类名方法: {}.{}", signature.getDeclaringTypeName(), name);
        LOG.info("远程地址: {}", request.getRemoteAddr());

        // 打印请求参数
        Object[] args = joinPoint.getArgs();

        // 排除特殊类型的参数，如文件类型
        Object[] arguments = new Object[args.length];
        for (int i = 0; i < args.length; i++) {
            if (args[i] instanceof ServletRequest
                    || args[i] instanceof ServletResponse
                    || args[i] instanceof MultipartFile) {
                continue;
            }
            arguments[i] = args[i];
        }
        LOG.info("请求参数: {}", JSONObject.toJSONString(arguments, LOG_FIELDS));
    }

    @Around("controllerPointcut()")
    public Object doAround(ProceedingJoinPoint proceedingJoinPoint) throws Throwable {
        // MVC 已绑定的流水号供校验、控制器和订单事件共享；独立代理调用也要有自己的流水号。
        if (MDC.get(LogInterceptor.LOG_ID) != null) { return invoke(proceedingJoinPoint); }
        try (var ignored = MDC.putCloseable(LogInterceptor.LOG_ID, LogInterceptor.newLogId())) {
            return invoke(proceedingJoinPoint);
        }
    }

    private Object invoke(ProceedingJoinPoint proceedingJoinPoint) throws Throwable {
        if (!LOG.isInfoEnabled()) { return proceedingJoinPoint.proceed(); }
        long startTime = System.currentTimeMillis();
        // 合并到同一层环绕通知，确保先绑定流水号，且关闭 INFO 后不再创建独立的前置通知。
        doBefore(proceedingJoinPoint);
        Object result = proceedingJoinPoint.proceed();
        if (LOG.isInfoEnabled()) {
            LOG.info("返回结果: {}", JSONObject.toJSONString(result, LOG_FIELDS));
            LOG.info("------------- 结束 耗时：{} ms -------------", System.currentTimeMillis() - startTime);
        }
        return result;
    }

}
