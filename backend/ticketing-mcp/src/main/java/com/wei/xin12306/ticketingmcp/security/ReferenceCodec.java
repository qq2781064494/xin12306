package com.wei.xin12306.ticketingmcp.security;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.ticketingmcp.TicketingMcpProperties;
import com.wei.xin12306.ticketingmcp.ToolFailure;
import org.springframework.stereotype.Component;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.Base64;
import java.util.Set;

/** 个人引用绑定主体、用途和有效期；引用不可替代委托和后端归属校验。 */
@Component
public class ReferenceCodec {
    private final byte[] key;
    private final ObjectMapper mapper;
    public record Reference(String subject, String kind, String id, long expires) { }
    public ReferenceCodec(TicketingMcpProperties properties, ObjectMapper mapper) {
        key = properties.referenceSecret().getBytes(StandardCharsets.UTF_8); this.mapper = mapper;
    }
    public String encode(Delegation grant, String kind, String id) {
        return encode(subject(grant, kind), kind, id, grant.expiresAt());
    }
    private String subject(Delegation grant, String kind) {
        // 操作引用跨授权跟进，绑定同一会员，但负载中不直接编码其会员号。
        return kind.startsWith("booking-") ? Base64.getUrlEncoder().withoutPadding()
                .encodeToString(sign("subject/" + grant.memberId())) : grant.memberId();
    }
    /** 匿名组合需求仅供同伴共同核对区间容量，不能作为个人报价、订单或购票授权。 */
    public String encodeCapacity(Delegation grant, String payload) {
        return encode("", "capacity", payload, grant.expiresAt());
    }
    /** 历史订单只允许同一会员在列表中辨认；不能反解原始订单号或充当取消授权。 */
    public String historyOrder(Delegation grant, String id) {
        String pseudonym = Base64.getUrlEncoder().withoutPadding().encodeToString(
                sign("history/" + grant.memberId() + "/" + id));
        return encode(grant, "booking-history", pseudonym);
    }
    private String encode(String subject, String kind, String id, Instant expiresAt) {
        try {
            String body = Base64.getUrlEncoder().withoutPadding().encodeToString(mapper.writeValueAsBytes(
                    new Reference(subject, kind, id, expiresAt.getEpochSecond())));
            return body + "." + Base64.getUrlEncoder().withoutPadding().encodeToString(sign(body));
        } catch (java.io.IOException failure) { throw new IllegalStateException("Cannot encode reference"); }
    }
    public String decode(Delegation grant, String kind, String value) {
        return decode(subject(grant, kind), kind, value);
    }
    public String decodeCapacity(String value) {
        return decode("", "capacity", value);
    }
    private String decode(String subject, String kind, String value) {
        try {
            String[] parts = value.split("\\.", -1);
            if (parts.length != 2 || !MessageDigest.isEqual(sign(parts[0]), Base64.getUrlDecoder().decode(parts[1]))) {
                throw new ToolFailure("INVALID_REFERENCE");
            }
            Reference ref = mapper.readValue(Base64.getUrlDecoder().decode(parts[0]), Reference.class);
            if (!subject.equals(ref.subject()) || !kind.equals(ref.kind())) {
                throw new ToolFailure("INVALID_REFERENCE");
            }
            if (ref.expires() <= Instant.now().getEpochSecond()) {
                throw new ToolFailure(Set.of("offer", "quote", "capacity").contains(kind)
                        ? "REFERENCE_EXPIRED" : "INVALID_REFERENCE");
            }
            return ref.id();
        } catch (java.io.IOException | IllegalArgumentException malformed) { throw new ToolFailure("INVALID_REFERENCE"); }
    }
    private byte[] sign(String body) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256"); mac.init(new SecretKeySpec(key, "HmacSHA256"));
            return mac.doFinal(("ticketing-mcp/reference/v1:" + body).getBytes(StandardCharsets.UTF_8));
        } catch (java.security.GeneralSecurityException impossible) { throw new IllegalStateException(impossible); }
    }
}
