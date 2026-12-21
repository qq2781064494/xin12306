package com.wei.xin12306.business.feign;

import com.wei.xin12306.common.req.MemberTicketReq;
import com.wei.xin12306.common.req.MemberTicketDispatchReq;
import com.wei.xin12306.common.req.PassengerOwnershipReq;
import com.wei.xin12306.common.resp.CommonResp;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;

import java.util.List;

// @FeignClient("member")
@FeignClient(name = "member", url = "${member.service-url:http://127.0.0.1:8001}",
        configuration = com.wei.xin12306.business.config.MemberFeignConfiguration.class)
public interface MemberFeign {
    /** Never release stock until the member service has durably closed unissued work. */
    @PostMapping("/member/feign/ticket/close-unissued/{orderId}")
    CommonResp<Boolean> closeUnissued(@org.springframework.web.bind.annotation.PathVariable("orderId") Long orderId);

    @PostMapping("/member/feign/ticket/validate-passengers")
    CommonResp<Object> validatePassengers(@RequestBody com.wei.xin12306.common.req.PassengerOwnershipReq req);

    /** Returns ownership outcomes in input order. */
    @PostMapping("/member/feign/ticket/validate-passengers-batch")
    CommonResp<List<Boolean>> validatePassengersBatch(@RequestBody List<PassengerOwnershipReq> requests);

    /** Batch endpoint returns success only after the member-local transaction commits. */
    @PostMapping("/member/feign/ticket/batch")
    CommonResp<Object> saveBatch(@RequestBody com.wei.xin12306.common.req.MemberTicketBatchReq req);

    @PostMapping("/member/feign/ticket/batch-orders")
    CommonResp<Object> saveOrders(@RequestBody MemberTicketDispatchReq req);

    // 保存已出票车票会写入会员数据库，必须使用 POST 并携带 JSON 请求体。
    @PostMapping("/member/feign/ticket/save")
    CommonResp<Object> save(@RequestBody MemberTicketReq req);

}
