package com.wei.xin12306.common.exception;

public enum BusinessExceptionEnum {

    MEMBER_MOBILE_EXIST("手机号已存在", "10001"),
    MEMBER_MOBILE_NOT_EXIST("请先获取短信验证码", "10002"),
    MEMBER_MOBILE_CODE_ERROR("短信验证码错误", "10003"),
    BUSINESS_STATION_NAME_UNIQUE_ERROR("车站已存在", "20001"),
    BUSINESS_TRAIN_CODE_UNIQUE_ERROR("车次编号已存在", "20002"),
    BUSINESS_TRAIN_STATION_INDEX_UNIQUE_ERROR("同车次站序已存在", "20003"),
    BUSINESS_TRAIN_STATION_NAME_UNIQUE_ERROR("同车次站名已存在", "20004"),
    BUSINESS_TRAIN_CARRIAGE_INDEX_UNIQUE_ERROR("同车次厢号已存在", "20005"),
    CONFIRM_ORDER_TICKET_COUNT_ERROR("余票不足", "30001"),
    CONFIRM_ORDER_EXCEPTION("服务器忙，请稍候重试", "30002"),
    CONFIRM_ORDER_LOCK_FAIL("当前抢票人数过多，请稍候重试", "30003"),
    CONFIRM_ORDER_FLOW_EXCEPTION("当前抢票人数太多了，请稍候重试", "30004"),
    CONFIRM_ORDER_SK_TOKEN_FAIL("当前抢票人数过多，请5秒后重试", "30005");
    private String desc;
    private String code;

    BusinessExceptionEnum(String desc, String code) {
        this.desc = desc;
        this.code = code;
    }
    BusinessExceptionEnum() {
    }

    public String getDesc() {
        return desc;
    }

    public void setDesc(String desc) {
        this.desc = desc;
    }

    public String getCode() {
        return code;
    }

    public void setCode(String code) {
        this.code = code;
    }

    @Override
    public String toString() {
        return "BusinessExceptionEnum{" +
                "desc='" + desc + '\'' +
                ", code=" + code +
                '}';
    }
}
