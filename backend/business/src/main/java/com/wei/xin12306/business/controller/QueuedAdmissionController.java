package com.wei.xin12306.business.controller;

import com.wei.xin12306.business.req.ConfirmOrderDoReq;
import com.wei.xin12306.business.service.QueuedAdmissionService;
import com.wei.xin12306.business.service.QueuedAdmissionService.Status;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.CommonResp;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.validation.Valid;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.context.request.async.DeferredResult;

@RestController
@RequestMapping("/confirm-order/requests")
@ConditionalOnProperty(name = "orders.queue.enabled", havingValue = "true")
public class QueuedAdmissionController {
    private final QueuedAdmissionService admission;

    public QueuedAdmissionController(QueuedAdmissionService admission) {
        this.admission = admission;
    }

    @PostMapping
    public DeferredResult<ResponseEntity<CommonResp<Status>>> enqueue(@Valid @RequestBody ConfirmOrderDoReq req,
                                                                       HttpServletRequest request) {
        // Capture member ID on the authenticated servlet thread before handing the response to the MQ callback.
        return admission.enqueue(req, LoginMemberContext.getId(), request);
    }

    @GetMapping("/{requestId}")
    public CommonResp<Status> status(@PathVariable String requestId) {
        return new CommonResp<>(admission.status(requestId, LoginMemberContext.getId()));
    }
}
