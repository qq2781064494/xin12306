package com.wei.xin12306.business.controller;

import com.wei.xin12306.business.service.BookingIntentService;
import com.wei.xin12306.business.service.BookingIntentService.*;
import com.wei.xin12306.business.service.BookingLedger;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.CommonResp;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.validation.Valid;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.validation.BindException;
import org.springframework.web.bind.annotation.*;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

/**
 * 会员拦截器负责校验登录 token。此处不用 *Controller 类名，避免通用 LogAspect 记录
 * 乘车人、图形码、确认凭据和服务头。准备/执行/核单还必须通过独立的票务桥接认证。
 */
@RestController
@RequestMapping("/internal/ticketing")
public class BookingApi {
    private final BookingIntentService service;
    private final byte[] key;

    public BookingApi(BookingIntentService service, @Value("${orders.booking-intents.bridge-key:}") String bridgeKey) {
        this.service = service;
        this.key = bridgeKey.isBlank() ? new byte[0] : bridgeKey.getBytes(StandardCharsets.UTF_8);
    }

    @ModelAttribute
    void protect(HttpServletResponse response) {
        response.setHeader("Cache-Control", "no-store");
    }

    private long bridge(HttpServletRequest request) {
        String supplied = request.getHeader("X-Ticketing-Key");
        if (key.length < 32 || supplied == null || !MessageDigest.isEqual(key, supplied.getBytes(StandardCharsets.UTF_8))) {
            throw new Forbidden();
        }
        return LoginMemberContext.getId();
    }

    @PostMapping("/intents")
    public CommonResp<Status> prepare(@Valid @RequestBody Prepare body, HttpServletRequest request) {
        return new CommonResp<>(service.prepare(bridge(request), request.getHeader("token"), body));
    }

    @PostMapping("/cancel-intents")
    public CommonResp<Status> prepareCancel(@Valid @RequestBody Cancel body, HttpServletRequest request) {
        return new CommonResp<>(service.prepareCancel(bridge(request), body));
    }

    @GetMapping("/operations/{operationId}")
    public CommonResp<Status> status(@PathVariable String operationId, HttpServletRequest request) {
        return new CommonResp<>(service.status(bridge(request), operationId));
    }

    // 这两个入口只服务本人登录的票务确认页。不能向模型注册验证码工具。
    @GetMapping("/intents/{intentId}/review")
    public CommonResp<Review> review(@PathVariable String intentId, @RequestParam String operationId,
                                     HttpServletRequest request) {
        return new CommonResp<>(service.review(LoginMemberContext.getId(), request.getHeader("token"),
                intentId, operationId));
    }

    @PostMapping("/intents/{intentId}/confirm")
    public CommonResp<Confirmation> confirm(@PathVariable String intentId, @Valid @RequestBody Consent body) {
        return new CommonResp<>(service.confirm(LoginMemberContext.getId(), intentId, body));
    }

    @PostMapping("/intents/{intentId}/submit")
    public CommonResp<Status> submit(@PathVariable String intentId, @Valid @RequestBody Submission body,
                                     HttpServletRequest request) {
        return new CommonResp<>(service.submit(bridge(request), request.getHeader("token"), intentId, body));
    }

    @PostMapping("/cancel-intents/{intentId}/execute")
    public CommonResp<Status> cancel(@PathVariable String intentId, @Valid @RequestBody Submission body,
                                     HttpServletRequest request) {
        return new CommonResp<>(service.cancel(bridge(request), intentId, body));
    }

    private static final class Forbidden extends RuntimeException { }

    @ExceptionHandler({Forbidden.class, BookingLedger.Missing.class, IllegalArgumentException.class,
            BindException.class, HttpMessageNotReadableException.class})
    ResponseEntity<CommonResp<Void>> failure(Exception error) {
        int code = error instanceof Forbidden ? 403 : error instanceof BookingLedger.Missing ? 404
                : error instanceof IllegalArgumentException ? 409 : 400;
        String message = switch (code) {
            case 403 -> "未获票务桥接权限";
            case 404 -> "找不到该操作";
            case 409 -> "意图、凭据或票务状态已变化，请核对原操作";
            default -> "请核对请求字段";
        };
        return ResponseEntity.status(code).body(new CommonResp<>(false, Integer.toString(code), message, null));
    }
}
