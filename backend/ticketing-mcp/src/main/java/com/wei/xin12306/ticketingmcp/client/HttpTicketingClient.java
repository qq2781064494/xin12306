package com.wei.xin12306.ticketingmcp.client;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.ticketingmcp.TicketingMcpProperties;
import com.wei.xin12306.ticketingmcp.ToolFailure;
import com.wei.xin12306.ticketingmcp.security.Delegation;
import org.springframework.stereotype.Component;
import org.springframework.web.util.UriComponentsBuilder;

import java.io.IOException;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.*;

@Component
public class HttpTicketingClient implements TicketingClient {
    private static final int MAX_RESPONSE = 2 * 1024 * 1024;
    private final TicketingMcpProperties properties;
    private final ObjectMapper mapper;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2))
            .followRedirects(HttpClient.Redirect.NEVER).build();
    public HttpTicketingClient(TicketingMcpProperties properties, ObjectMapper mapper) {
        this.properties = properties; this.mapper = mapper;
    }
    @Override public JsonNode get(Operation operation, Map<String, Object> query, String resourceId, Delegation grant) {
        boolean resource = operation == Operation.QUEUE || operation == Operation.ADMISSION;
        if (resource && (resourceId == null || !(operation == Operation.QUEUE
                ? resourceId.matches("[1-9][0-9]{0,18}") : resourceId.matches("[0-9a-f]{64}")))
                || !resource && resourceId != null) { throw new ToolFailure("INVALID_REFERENCE"); }
        var uri = UriComponentsBuilder.fromUri(operation.member ? properties.memberUrl() : properties.businessUrl())
                .path(operation.path + (resource ? resourceId : ""));
        query.forEach(uri::queryParam);
        var request = HttpRequest.newBuilder(uri.build().encode().toUri()).timeout(Duration.ofMillis(properties.readTimeoutMillis()))
                .header("Accept", "application/json").header("token", grant.memberToken()).GET().build();
        return send(request);
    }
    @Override public JsonNode availability(Map<String, Object> body, Delegation grant) {
        var uri = UriComponentsBuilder.fromUri(properties.businessUrl()).path("/rail-availability/check").build().toUri();
        try {
            return send(HttpRequest.newBuilder(uri).timeout(Duration.ofMillis(properties.readTimeoutMillis()))
                    .header("Accept", "application/json").header("Content-Type", "application/json")
                    .header("token", grant.memberToken())
                    .POST(HttpRequest.BodyPublishers.ofByteArray(mapper.writeValueAsBytes(body))).build());
        } catch (IOException invalid) { throw new ToolFailure("INVALID_ARGUMENT"); }
    }
    @Override public JsonNode booking(Booking action, String resource, Map<String, Object> body, Delegation grant) {
        // 只允许受控执行器使用这五条路径。本人验证码/挑战、管理端和内部消息均不可调用。
        boolean read = action == Booking.STATUS;
        if (!properties.canReconcile() || !read && !properties.bookingEnabled()) { throw new ToolFailure("BOOKING_DISABLED"); }
        if (read || action == Booking.SUBMIT || action == Booking.CANCEL) {
            if (resource == null || !resource.matches("[a-f0-9]{32}")) { throw new ToolFailure("INVALID_REFERENCE"); }
        } else if (resource != null) { throw new ToolFailure("INVALID_REFERENCE"); }
        String op = read ? resource : (String) body.get("operationId");
        String scope = switch (action) {
            case PREPARE, SUBMIT -> "booking:write";
            case PREPARE_CANCEL, CANCEL -> "booking:cancel";
            case STATUS -> "booking:read";
        };
        if (op == null || !grant.operationIds().contains(op) || !grant.scopes().contains(scope)) {
            throw new ToolFailure("RESOURCE_NOT_ALLOWED");
        }
        String path = switch (action) {
            case PREPARE -> "/intents";
            case SUBMIT -> "/intents/" + resource + "/submit";
            case STATUS -> "/operations/" + resource;
            case PREPARE_CANCEL -> "/cancel-intents";
            case CANCEL -> "/cancel-intents/" + resource + "/execute";
        };
        var uri = UriComponentsBuilder.fromUri(properties.businessUrl()).path("/internal/ticketing" + path).build().toUri();
        var request = HttpRequest.newBuilder(uri).timeout(Duration.ofMillis(properties.readTimeoutMillis()))
                .header("Accept", "application/json").header("token", grant.memberToken())
                .header("X-Ticketing-Key", properties.bookingBridgeKey());
        try {
            if (!read) {
                request.header("Content-Type", "application/json")
                        .POST(HttpRequest.BodyPublishers.ofByteArray(mapper.writeValueAsBytes(body)));
            }
            return send(request.build());
        } catch (IOException invalid) { throw new ToolFailure("INVALID_ARGUMENT"); }
    }
    private JsonNode send(HttpRequest request) {
        var pending = http.sendAsync(request, info -> new LimitedBody());
        try {
            // 超时覆盖整个响应体；仅给 send/ofInputStream 设置超时不能限制慢速响应体。
            var response = pending.get(properties.readTimeoutMillis(), TimeUnit.MILLISECONDS);
            if (request.headers().firstValue("X-Ticketing-Key").isPresent()) {
                if (response.statusCode() == 404) { throw new ToolFailure("BOOKING_NOT_FOUND"); }
                if (response.statusCode() == 409) { throw new ToolFailure("BOOKING_CONFLICT"); }
                if (response.statusCode() == 403) { throw new ToolFailure("BRIDGE_DENIED"); }
            }
            if (response.statusCode() == 401 || response.statusCode() == 403) { throw new ToolFailure("UPSTREAM_UNAUTHORIZED"); }
            if (response.statusCode() < 200 || response.statusCode() >= 300) { throw new ToolFailure("UPSTREAM_UNAVAILABLE"); }
            JsonNode envelope = mapper.readTree(response.body());
            // HTTP 200 仍可能业务失败；缺字段与空列表语义不同。
            if (envelope == null || !envelope.isObject() || !envelope.path("success").isBoolean()
                    || !envelope.has("content")) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
            if (!envelope.path("success").booleanValue()) { throw new ToolFailure("UPSTREAM_BUSINESS_ERROR"); }
            if (envelope.path("content").isNull()) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
            return envelope.get("content");
        } catch (TimeoutException timeout) { pending.cancel(true); throw new ToolFailure("UPSTREAM_TIMEOUT"); }
        catch (ExecutionException failed) {
            if (failed.getCause() instanceof ToolFailure failure) { throw failure; }
            if (failed.getCause() instanceof java.net.http.HttpTimeoutException) { throw new ToolFailure("UPSTREAM_TIMEOUT"); }
            throw new ToolFailure("UPSTREAM_UNAVAILABLE");
        } catch (IOException invalid) { throw new ToolFailure("UPSTREAM_INVALID_RESPONSE"); }
        catch (InterruptedException interrupted) { pending.cancel(true); Thread.currentThread().interrupt(); throw new ToolFailure("UPSTREAM_UNAVAILABLE"); }
    }
    /** 对分块响应逐块限额，避免先把无限正文收进内存再检查长度。 */
    private static final class LimitedBody implements HttpResponse.BodySubscriber<byte[]> {
        private final CompletableFuture<byte[]> complete = new CompletableFuture<>();
        private final java.io.ByteArrayOutputStream bytes = new java.io.ByteArrayOutputStream();
        private Flow.Subscription subscription;
        @Override public CompletionStage<byte[]> getBody() { return complete; }
        @Override public void onSubscribe(Flow.Subscription value) { subscription = value; value.request(1); }
        @Override public void onNext(List<ByteBuffer> buffers) {
            for (var buffer : buffers) {
                if (buffer.remaining() > MAX_RESPONSE - bytes.size()) {
                    subscription.cancel(); complete.completeExceptionally(new ToolFailure("UPSTREAM_RESPONSE_TOO_LARGE")); return;
                }
                byte[] chunk = new byte[buffer.remaining()]; buffer.get(chunk); bytes.writeBytes(chunk);
            }
            subscription.request(1);
        }
        @Override public void onError(Throwable error) { complete.completeExceptionally(error); }
        @Override public void onComplete() { complete.complete(bytes.toByteArray()); }
    }
}
