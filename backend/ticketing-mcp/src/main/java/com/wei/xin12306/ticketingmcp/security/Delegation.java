package com.wei.xin12306.ticketingmcp.security;

import java.time.Instant;
import java.util.Set;

/** 原会员令牌仅供服务端固定接口调用；不得序列化到 MCP 工具结果或日志。 */
public record Delegation(String id, String memberId, String memberToken, Set<String> scopes,
                         Set<String> orderIds, Set<String> requestIds, Instant expiresAt, Set<String> operationIds) {
    public Delegation {
        // 升级前 Redis 中的只读委托不含 operationIds；缺少时不能取得任何新操作权。
        operationIds = operationIds == null ? Set.of() : Set.copyOf(operationIds);
    }
    public Delegation(String id, String memberId, String memberToken, Set<String> scopes,
                      Set<String> orderIds, Set<String> requestIds, Instant expiresAt) {
        this(id, memberId, memberToken, scopes, orderIds, requestIds, expiresAt, Set.of());
    }
    @Override public String toString() { return "Delegation[redacted]"; }
}
