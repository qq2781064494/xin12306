package com.wei.xin12306.common.req;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotEmpty;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

import java.util.List;

/** Several independently identified ticket orders delivered in one request. */
public record MemberTicketDispatchReq(
        @NotEmpty @Size(max = MemberTicketDispatchReq.MAX_ORDERS) List<@NotNull @Valid MemberTicketBatchReq> orders) {
    public static final int MAX_ORDERS = 32;
}
