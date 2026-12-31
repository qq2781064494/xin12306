package com.wei.xin12306.business.enums;

// 保留持久化状态码与前端字典使用的列序。
@lombok.Getter
@lombok.AllArgsConstructor
public enum ConfirmOrderStatusEnum {

    INIT("I", "初始"),
    PENDING("P", "处理中"),
    ISSUING("W", "待出票"),
    SUCCESS("S", "成功"),
    FAILURE("F", "失败"),
    EMPTY("E", "无票"),
    CANCEL("C", "取消");
    @lombok.Setter private String code;
    @lombok.Setter private String desc;

    @Override
    public String toString() {
        return "ConfirmOrderStatusEnum{" +
                "code='" + code + '\'' +
                ", desc='" + desc + '\'' +
                "} " + super.toString();
    }
}
