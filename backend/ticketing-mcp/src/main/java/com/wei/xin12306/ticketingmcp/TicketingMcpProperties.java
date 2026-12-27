package com.wei.xin12306.ticketingmcp;

import jakarta.validation.constraints.*;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

import java.net.URI;
import java.util.List;

/** 值来自独立的 Nacos 配置；调用者不能指定后端地址或放开未实现的写工具。 */
@Validated
@ConfigurationProperties(prefix = "ticketing.mcp")
public record TicketingMcpProperties(
        @NotNull URI businessUrl, @NotNull URI memberUrl,
        @NotBlank @Size(min = 32) String referenceSecret,
        @NotEmpty List<String> allowedOrigins,
        boolean queueStatusEnabled,
        @Min(1) @Max(1000) int requestsPerMinute,
        @Min(1) @Max(64) int maxConcurrentRequests,
        @Min(100) @Max(30000) int readTimeoutMillis, boolean bookingEnabled, String bookingBridgeKey) {
    public TicketingMcpProperties {
        // 只允许运维配置的固定 HTTP(S) 根地址；工具参数不参与寻址。
        for (URI uri : new URI[]{businessUrl, memberUrl}) {
            if (uri != null && (!List.of("http", "https").contains(uri.getScheme())
                    || uri.getHost() == null || uri.getUserInfo() != null || uri.getQuery() != null
                    || uri.getFragment() != null)) {
                throw new IllegalArgumentException("Invalid ticketing application URL");
            }
        }
        bookingBridgeKey = bookingBridgeKey == null ? "" : bookingBridgeKey;
        if ((bookingEnabled || !bookingBridgeKey.isEmpty()) &&
                (!bookingBridgeKey.matches("[!-~]{32,512}") || bookingBridgeKey.equals(referenceSecret))) {
            throw new IllegalArgumentException("Independent booking bridge credential required");
        }
    }
    // 停止新意图和写入后，有有效桥接凭据的服务仍可核对未决操作。
    public boolean canReconcile() { return !bookingBridgeKey.isBlank(); }
    @Override public String toString() { return "TicketingMcpProperties[redacted]"; }
}
