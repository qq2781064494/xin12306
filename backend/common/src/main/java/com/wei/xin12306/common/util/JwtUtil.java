package com.wei.xin12306.common.util;

import cn.hutool.core.date.DateField;
import cn.hutool.core.date.DateTime;
import cn.hutool.crypto.GlobalBouncyCastleProvider;
import cn.hutool.json.JSONObject;
import cn.hutool.jwt.JWT;
import cn.hutool.jwt.JWTPayload;
import cn.hutool.jwt.JWTUtil;

import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;

public class JwtUtil {
    private static volatile byte[] configuredKey;

    /** Install the validated startup configuration; callers never read process env directly. */
    public static void configure(String secret) {
        if (secret == null || secret.length() < 16) {
            throw new IllegalStateException("auth.jwt-secret must contain at least 16 characters");
        }
        configuredKey = secret.getBytes(StandardCharsets.UTF_8);
    }

    // 会员服务和业务服务使用与网关一致的 UTF-8 密钥，缺失配置时拒绝签发和校验。
    private static byte[] signingKey() {
        if (configuredKey == null) {
            throw new IllegalStateException("JWT configuration has not been initialized");
        }
        return configuredKey.clone();
    }

    public static String createToken(Long id, String mobile) {
        GlobalBouncyCastleProvider.setUseBouncyCastle(false);
        DateTime now = DateTime.now();
        DateTime expTime = now.offsetNew(DateField.HOUR, 24);
        Map<String, Object> payload = new HashMap<>();
        // 签发时间
        payload.put(JWTPayload.ISSUED_AT, now);
        // 过期时间
        payload.put(JWTPayload.EXPIRES_AT, expTime);
        // 生效时间
        payload.put(JWTPayload.NOT_BEFORE, now);
        // 内容
        payload.put("id", id);
        payload.put("mobile", mobile);
        return JWTUtil.createToken(payload, signingKey());
    }

    public static boolean validate(String token) {
        return verified(token) != null;
    }

    /** 只取本次验签且在有效期内的载荷，不在请求之间缓存令牌或身份。 */
    public static JSONObject verifiedPayload(String token) {
        JWT jwt = verified(token);
        return jwt == null ? null : payload(jwt);
    }

    private static JWT verified(String token) {
        GlobalBouncyCastleProvider.setUseBouncyCastle(false);
        // 配置错误必须单独抛出，只有格式或签名有误的令牌按未登录处理。
        byte[] key = signingKey();
        try {
            JWT jwt = JWTUtil.parseToken(token).setKey(key);
            return jwt.validate(0) ? jwt : null;
        } catch (RuntimeException malformed) {
            return null;
        }
    }

    // 兼容仅解析的旧调用；认证入口必须使用 verifiedPayload。
    public static JSONObject getJSONObject(String token) {
        GlobalBouncyCastleProvider.setUseBouncyCastle(false);
        return payload(JWTUtil.parseToken(token).setKey(signingKey()));
    }

    private static JSONObject payload(JWT jwt) {
        JSONObject payloads = jwt.getPayloads();
        payloads.remove(JWTPayload.ISSUED_AT);
        payloads.remove(JWTPayload.EXPIRES_AT);
        payloads.remove(JWTPayload.NOT_BEFORE);
        return payloads;
    }
}
