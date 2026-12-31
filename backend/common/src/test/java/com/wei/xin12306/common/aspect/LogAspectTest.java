package com.wei.xin12306.common.aspect;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.wei.xin12306.common.interceptor.LogInterceptor;
import jakarta.servlet.ServletRequest;
import jakarta.servlet.ServletResponse;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.aop.aspectj.annotation.AspectJProxyFactory;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;
import org.springframework.web.context.request.async.DeferredResult;
import org.springframework.web.multipart.MultipartFile;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** 真实 Spring 代理，日志仅使用合成输入并在内存核对。 */
class LogAspectTest {
    private final Logger logger = (Logger) LoggerFactory.getLogger(LogAspect.class);
    private final Level level = logger.getLevel();
    private final boolean additive = logger.isAdditive();
    private final ListAppender<ILoggingEvent> log = new ListAppender<>();
    private final MockHttpServletRequest req = new MockHttpServletRequest("POST", "/synthetic");
    private final MockHttpServletResponse resp = new MockHttpServletResponse();
    private final LogInterceptor interceptor = new LogInterceptor();
    private final SyntheticLogController target = new SyntheticLogController();
    private SyntheticLogController controller;

    @BeforeEach
    void setup() {
        var factory = new AspectJProxyFactory(target);
        factory.addAspect(new LogAspect());
        controller = factory.getProxy();
        logger.setAdditive(false);
        logger.addAppender(log);
        log.start();
        RequestContextHolder.setRequestAttributes(new ServletRequestAttributes(req));
    }

    @AfterEach
    void cleanup() {
        logger.detachAppender(log);
        logger.setLevel(level);
        logger.setAdditive(additive);
        log.stop();
        RequestContextHolder.resetRequestAttributes();
        MDC.remove("LOG_ID");
    }

    @Test
    void warnSkipsBothPayloadsAndKeepsTheRequestId() throws Exception {
        logger.setLevel(Level.WARN);
        interceptor.preHandle(req, resp, controller);
        String id = MDC.get("LOG_ID");
        var input = new SyntheticLogController.Payload();
        assertSame(target.output, controller.echo(input, req, resp, null));
        assertEquals(List.of(id), target.ids);
        assertEquals(0, input.reads + target.output.reads);
        assertTrue(log.list.isEmpty());
        interceptor.afterCompletion(req, resp, controller, null);
        assertNull(MDC.get("LOG_ID"));
    }

    @Test
    void infoFiltersNestedFieldsAndServletArgumentsWithoutChangingTheResponse() {
        logger.setLevel(Level.INFO);
        var input = new SyntheticLogController.Payload();
        var file = new MockMultipartFile("skip-file", new byte[]{1, 2});
        assertSame(target.output, controller.echo(input, req, resp, file));
        assertEquals(1, input.reads);
        assertEquals(1, target.output.reads);
        var messages = log.list.stream().map(ILoggingEvent::getFormattedMessage).toList();
        assertTrue(messages.stream().anyMatch(m -> m.startsWith("请求参数: ") && m.contains("public")
                && m.endsWith(",null,null,null]")));
        assertTrue(messages.stream().anyMatch(m -> m.startsWith("返回结果: ") && m.contains("public")));
        assertFalse(messages.toString().matches("(?s).*(fake-token|fake-password|skip-file).*"));
        assertEquals("fake-token", target.output.getNested().get("token"));
    }

    @Test
    void standaloneProxyPropagatesTheSameFailureAndClearsItsOwnId() {
        logger.setLevel(Level.WARN);
        assertSame(target.error, assertThrows(IllegalArgumentException.class, controller::fail));
        assertNotNull(target.ids.get(0));
        assertNull(MDC.get("LOG_ID"));
    }

    @Test
    void asyncRedispatchUsesOriginalIdWithoutLeakingToAnotherRequest() throws Exception {
        logger.setLevel(Level.WARN);
        // 模拟原线程先处理另一请求，再回到已完成的 DeferredResult。
        var seen = new ArrayList<String>();
        // 额外检查每一轮 MVC 分派时后续拦截器真正读取到的流水号。
        var observer = new org.springframework.web.servlet.HandlerInterceptor() {
            @Override public boolean preHandle(jakarta.servlet.http.HttpServletRequest request,
                    jakarta.servlet.http.HttpServletResponse response, Object handler) {
                seen.add(MDC.get("LOG_ID"));
                return true;
            }
        };
        var mvc = MockMvcBuilders.standaloneSetup(controller).addInterceptors(interceptor, observer).build();
        var pending = mvc.perform(get("/defer")).andExpect(request().asyncStarted()).andReturn();
        assertNull(MDC.get("LOG_ID"));
        interceptor.preHandle(req, resp, controller);
        assertNotEquals(target.ids.get(0), MDC.get("LOG_ID"));
        interceptor.afterCompletion(req, resp, controller, target.error);
        assertNull(MDC.get("LOG_ID"));
        mvc.perform(asyncDispatch(pending)).andExpect(status().isOk()).andExpect(content().string(target.ids.get(0)));
        assertEquals(1, target.ids.size());
        assertEquals(List.of(target.ids.get(0), target.ids.get(0)), seen);
        assertNull(MDC.get("LOG_ID"));
    }
}

@RestController
class SyntheticLogController {
    static final class Payload {
        int reads;
        public String getPassword() { throw new AssertionError("credential getter read"); }
        public Map<String, String> getNested() {
            reads++;
            return Map.of("token", "fake-token", "password", "fake-password", "name", "public");
        }
    }

    final Payload output = new Payload();
    final IllegalArgumentException error = new IllegalArgumentException("synthetic");
    final List<String> ids = new ArrayList<>();

    public Payload echo(Payload input, ServletRequest req, ServletResponse resp, MultipartFile file) {
        ids.add(MDC.get("LOG_ID"));
        return output;
    }

    public void fail() {
        ids.add(MDC.get("LOG_ID"));
        throw error;
    }

    @GetMapping("/defer")
    public DeferredResult<String> defer() {
        ids.add(MDC.get("LOG_ID"));
        var result = new DeferredResult<String>();
        result.setResult(MDC.get("LOG_ID"));
        return result;
    }
}
