package com.wei.xin12306.ticketingmcp.security;

/** Redis 是委托与撤销的权威来源；依赖不可用时不回退成本地缓存。 */
public interface DelegationStore {
    void save(String bearer, Delegation delegation);
    Delegation find(String bearer);
    void revoke(String bearer);
    boolean allowRequest(String memberId, int limit);
}
