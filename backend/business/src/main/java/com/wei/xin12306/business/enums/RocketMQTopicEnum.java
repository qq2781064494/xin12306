package com.wei.xin12306.business.enums;

// 保留话题编码及原有的日志格式。
@lombok.Getter
@lombok.AllArgsConstructor
public enum RocketMQTopicEnum {

    CONFIRM_ORDER("CONFIRM_ORDER", "确认订单排队");
    @lombok.Setter private String code;
    @lombok.Setter private String desc;

    @Override
    public String toString() {
        return "RocketMQTopicEnum{" +
                "code='" + code + '\'' +
                ", desc='" + desc + '\'' +
                "} " + super.toString();
    }
}
