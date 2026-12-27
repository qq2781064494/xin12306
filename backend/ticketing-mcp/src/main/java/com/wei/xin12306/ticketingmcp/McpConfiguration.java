package com.wei.xin12306.ticketingmcp;

import com.wei.xin12306.ticketingmcp.security.Delegation;
import com.wei.xin12306.ticketingmcp.security.McpSecurityFilter;
import com.wei.xin12306.ticketingmcp.tool.TicketingTools;
import com.wei.xin12306.ticketingmcp.tool.ToolCatalog;
import io.modelcontextprotocol.common.McpTransportContext;
import io.modelcontextprotocol.server.McpServer;
import io.modelcontextprotocol.server.McpStatelessServerHandler;
import io.modelcontextprotocol.server.McpStatelessSyncServer;
import io.modelcontextprotocol.server.transport.HttpServletStatelessServerTransport;
import io.modelcontextprotocol.spec.McpSchema;
import io.modelcontextprotocol.spec.McpStatelessServerTransport;
import org.springframework.boot.web.servlet.ServletRegistrationBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import reactor.core.publisher.Mono;

import java.time.Duration;
import java.util.Map;

/** 官方 SDK 负责 JSON-RPC、版本协商和 Streamable HTTP；工具名单按每次委托过滤。 */
@Configuration
public class McpConfiguration {
    @Bean
    HttpServletStatelessServerTransport mcpTransport() {
        return HttpServletStatelessServerTransport.builder().messageEndpoint("/mcp").maxRequestSize(65536)
                .contextExtractor(request -> McpTransportContext.create(Map.of(McpSecurityFilter.GRANT,
                        request.getAttribute(McpSecurityFilter.GRANT)))).build();
    }
    @Bean
    ServletRegistrationBean<HttpServletStatelessServerTransport> mcpServlet(HttpServletStatelessServerTransport transport,
                                                                           McpStatelessSyncServer server) {
        var registration = new ServletRegistrationBean<>(transport, "/mcp");
        registration.setAsyncSupported(true); registration.setLoadOnStartup(1); return registration;
    }
    @Bean(destroyMethod = "close")
    McpStatelessSyncServer mcpServer(HttpServletStatelessServerTransport transport, ToolCatalog catalog, TicketingTools tools) {
        // 使用 SDK 的 handler 装饰点，避免修改全局工具注册表造成跨会员目录串扰。
        McpStatelessServerTransport scoped = new McpStatelessServerTransport() {
            @Override public void setMcpHandler(McpStatelessServerHandler delegate) {
                transport.setMcpHandler(new McpStatelessServerHandler() {
                    @Override public Mono<McpSchema.JSONRPCResponse> handleRequest(McpTransportContext context, McpSchema.JSONRPCRequest request) {
                        return delegate.handleRequest(context, request).map(response -> {
                            if (!"tools/list".equals(request.method()) || response.error() != null) { return response; }
                            var grant = (Delegation) context.get(McpSecurityFilter.GRANT);
                            return new McpSchema.JSONRPCResponse(response.jsonrpc(), response.id(),
                                    new McpSchema.ListToolsResult(catalog.visible(grant), null), null);
                        });
                    }
                    @Override public Mono<Void> handleNotification(McpTransportContext context, McpSchema.JSONRPCNotification notification) {
                        return delegate.handleNotification(context, notification);
                    }
                });
            }
            @Override public Mono<Void> closeGracefully() { return transport.closeGracefully(); }
        };
        var builder = McpServer.sync(scoped).serverInfo("xin12306-ticketing", "1.0.0")
                .requestTimeout(Duration.ofSeconds(30))
                .instructions("项目模拟票务。库存不保留，受理成功不代表出票。仅本人确认后的受控执行器可提交或取消；未决结果按原操作号核对。");
        for (var definition : catalog.definitions()) {
            builder.toolCall(definition.tool(), (context, request) -> tools.call(request.name(), request.arguments(),
                    (Delegation) context.get(McpSecurityFilter.GRANT)));
        }
        return builder.build();
    }
}
