package com.wei.xin12306.business.controller;

import com.wei.xin12306.business.service.MemberOrderReadService;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.resp.PageResp;
import jakarta.validation.Valid;
import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;
import java.util.Set;

/** 会员身份只从已校验的登录上下文读取。沿用 BookingApi 的命名以避免通用日志记录个人订单。 */
@RestController
public class MemberOrderReadApi {
    private static final Set<String> FIELDS = Set.of("page", "size", "trainCode", "fromDate", "toDate", "status");
    private final MemberOrderReadService service;

    public MemberOrderReadApi(MemberOrderReadService service) { this.service = service; }

    @GetMapping("/confirm-order/my-orders")
    public ResponseEntity<CommonResp<PageResp<MemberOrderReadService.Order>>> list(
            @Valid MemberOrderReadService.Query query, @RequestParam Map<String, String> fields) {
        if (LoginMemberContext.getMember() == null || LoginMemberContext.getId() == null) {
            return ResponseEntity.status(401).build();
        }
        if (!FIELDS.containsAll(fields.keySet())) { return ResponseEntity.badRequest().build(); }
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .body(new CommonResp<>(service.list(LoginMemberContext.getId(), query)));
    }
}
