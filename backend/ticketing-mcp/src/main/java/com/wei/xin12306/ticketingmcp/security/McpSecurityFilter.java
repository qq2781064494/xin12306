package com.wei.xin12306.ticketingmcp.security;

import com.wei.xin12306.ticketingmcp.TicketingMcpProperties;
import com.wei.xin12306.ticketingmcp.ToolFailure;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.util.concurrent.Semaphore;

/** 每次请求重新查委托；SDK 切线程时通过显式 transport context 传递，不用 ThreadLocal。 */
@Component
public class McpSecurityFilter extends OncePerRequestFilter {
    public static final String GRANT = "ticketing-mcp.delegation";
    private final DelegationService auth;
    private final DelegationStore store;
    private final TicketingMcpProperties properties;
    private final Semaphore concurrent;
    public McpSecurityFilter(DelegationService auth, DelegationStore store, TicketingMcpProperties properties) {
        this.auth = auth; this.store = store; this.properties = properties;
        concurrent = new Semaphore(properties.maxConcurrentRequests());
    }
    @Override protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        response.setHeader("Cache-Control", "no-store");
        String origin = request.getHeader("Origin");
        if (origin != null && !properties.allowedOrigins().contains(origin)) { response.setStatus(403); return; }
        // 仅本机监听，附加 Host 校验阻止浏览器 DNS rebinding；不信任转发来的 Host。
        String host = request.getServerName();
        if (!java.util.Set.of("localhost", "127.0.0.1", "[::1]", "::1").contains(host)) { response.setStatus(421); return; }
        if (origin != null) {
            response.setHeader("Access-Control-Allow-Origin", origin);
            response.setHeader("Vary", "Origin");
            response.setHeader("Access-Control-Allow-Headers", "Authorization,Content-Type,Accept,MCP-Protocol-Version,token");
            response.setHeader("Access-Control-Allow-Methods", "POST,GET,DELETE,OPTIONS");
        }
        if ("OPTIONS".equals(request.getMethod())) { response.setStatus(204); return; }
        if (request.getContentLengthLong() > 65536) { response.setStatus(413); return; }
        if (!concurrent.tryAcquire()) { response.setHeader("Retry-After", "1"); response.setStatus(429); return; }
        try {
            if ("/mcp".equals(request.getServletPath())) {
                Delegation grant;
                try {
                    grant = auth.authenticate(request.getHeader("Authorization"));
                    if (!store.allowRequest(grant.memberId(), properties.requestsPerMinute())) {
                        response.setHeader("Retry-After", "60"); response.setStatus(429); return;
                    }
                } catch (ToolFailure unauthenticated) { response.setStatus(401); return; }
                catch (RuntimeException unavailable) { response.setStatus(503); return; }
                request.setAttribute(GRANT, grant);
            }
            chain.doFilter(request, response);
        } finally { concurrent.release(); }
    }
}
