package com.wei.xin12306.common.req;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;
import java.util.List;

/** Stable order identity and an atomic set of passenger tickets. */
public class MemberTicketBatchReq {
    @NotNull
    private Long orderId;
    @NotNull
    @Size(min = 1, max = 5)
    @Valid
    private List<MemberTicketReq> tickets;

    public Long getOrderId() { return orderId; }
    public void setOrderId(Long orderId) { this.orderId = orderId; }
    public List<MemberTicketReq> getTickets() { return tickets; }
    public void setTickets(List<MemberTicketReq> tickets) { this.tickets = tickets; }
}
