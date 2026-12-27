package com.wei.xin12306.ticketingmcp.security;

import com.wei.xin12306.ticketingmcp.ToolFailure;
import com.wei.xin12306.ticketingmcp.TicketingMcpProperties;
import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.Map;
import java.util.Set;
import java.util.LinkedHashMap;

/** 受信票务界面专用入口；登录令牌和访问令牌都不作为模型工具参数。 */
@RestController
@RequestMapping("/auth/delegations")
public class DelegationController {
    private final DelegationService service;
    private final ReferenceCodec references;
    private final TicketingMcpProperties properties;
    public DelegationController(DelegationService service, ReferenceCodec references, TicketingMcpProperties properties) {
        this.service = service; this.references = references; this.properties = properties;
    }
    public record GrantRequest(@NotEmpty Set<String> scopes, @NotNull @Size(max = 20) Set<String> orderIds,
                               @NotNull @Size(max = 20) Set<String> requestIds, @Min(60) @Max(3600) int ttlSeconds,
                               @Size(max = 20) Set<String> operationIds) { }
    @PostMapping
    public ResponseEntity<?> create(@RequestHeader("token") String memberToken, @Valid @RequestBody GrantRequest request) {
        if ((!properties.bookingEnabled() && (request.scopes().contains("booking:write") || request.scopes().contains("booking:cancel")))
                || !properties.canReconcile() && request.scopes().contains("booking:read")) {
            throw new ToolFailure("BOOKING_DISABLED");
        }
        var issued = service.issue(memberToken, request.scopes(), request.orderIds(), request.requestIds(), request.ttlSeconds(),
                request.operationIds() == null ? Set.of() : request.operationIds());
        var grant = issued.delegation();
        return ResponseEntity.ok().body(Map.of(
                "accessToken", issued.accessToken(), "tokenType", "Bearer", "expiresAt", grant.expiresAt(), "scopes", grant.scopes(),
                "orders", grant.orderIds().stream().map(id -> Map.of("orderId", id, "orderRef", references.encode(grant, "order", id))).toList(),
                "requests", grant.requestIds().stream().map(id -> Map.of("requestId", id, "requestRef", references.encode(grant, "admission", id))).toList()));
    }
    // 供受信连接器在托管前核对委托主体；不向模型或调用方返回会员 JWT 和业务引用。
    @GetMapping("/current")
    public ResponseEntity<?> current(@RequestHeader("Authorization") String authorization) {
        var grant = service.authenticate(authorization);
        var view = new LinkedHashMap<String, Object>(Map.of("memberId", grant.memberId(), "scopes", grant.scopes(),
                "expiresAt", grant.expiresAt()));
        if (!grant.operationIds().isEmpty()) { view.put("operationIds", grant.operationIds()); }
        return ResponseEntity.ok(view);
    }
    @DeleteMapping("/current")
    public ResponseEntity<Void> revoke(@RequestHeader("Authorization") String authorization) {
        service.revoke(authorization); return ResponseEntity.noContent().build();
    }
    @ExceptionHandler(ToolFailure.class)
    public ResponseEntity<?> failure(ToolFailure failure) {
        return ResponseEntity.status("UNAUTHENTICATED".equals(failure.code()) ? 401 : 400)
                .body(Map.of("code", failure.code()));
    }
}
