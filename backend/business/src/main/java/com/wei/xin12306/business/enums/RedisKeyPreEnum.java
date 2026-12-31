package com.wei.xin12306.business.enums;

// 内部前缀保持只读，避免与用户验证码键混用。
@lombok.Getter
@lombok.AllArgsConstructor
public enum RedisKeyPreEnum {

    CONFIRM_ORDER("LOCK_CONFIRM_ORDER", "购票锁"),
    SK_TOKEN("LOCK_SK_TOKEN", "令牌锁"),
    SK_TOKEN_COUNT("SK_TOKEN_COUNT", "令牌数"),
    SOLD_OUT_HINT("orders:soldout:", "售罄提示"),
    ADMISSION_PERMIT("orders:permit:", "购票准入名额"),
    BOOKING_HANDOFF("orders:intent:", "本人已验证的短时受理凭据");

    private final String code;

    private final String desc;

    public static boolean isInternalAdmissionKey(String key) {
        return key.startsWith(SOLD_OUT_HINT.code) || key.startsWith(ADMISSION_PERMIT.code)
                || key.startsWith(BOOKING_HANDOFF.code);
    }
}
