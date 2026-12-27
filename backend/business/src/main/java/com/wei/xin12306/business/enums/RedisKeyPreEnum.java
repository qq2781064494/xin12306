package com.wei.xin12306.business.enums;

public enum RedisKeyPreEnum {

    CONFIRM_ORDER("LOCK_CONFIRM_ORDER", "购票锁"),
    SK_TOKEN("LOCK_SK_TOKEN", "令牌锁"),
    SK_TOKEN_COUNT("SK_TOKEN_COUNT", "令牌数"),
    SOLD_OUT_HINT("orders:soldout:", "售罄提示"),
    ADMISSION_PERMIT("orders:permit:", "购票准入名额"),
    BOOKING_HANDOFF("orders:intent:", "本人已验证的短时受理凭据");

    private final String code;

    private final String desc;

    RedisKeyPreEnum(String code, String desc) {
        this.code = code;
        this.desc = desc;
    }

    public String getCode() {
        return code;
    }

    public String getDesc() {
        return desc;
    }

    public static boolean isInternalAdmissionKey(String key) {
        return key.startsWith(SOLD_OUT_HINT.code) || key.startsWith(ADMISSION_PERMIT.code)
                || key.startsWith(BOOKING_HANDOFF.code);
    }
}
