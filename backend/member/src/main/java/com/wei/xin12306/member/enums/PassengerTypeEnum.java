package com.wei.xin12306.member.enums;

import java.util.ArrayList;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.List;

/**
 * 乘车人类型，用于后台录入和订单中的乘客类型校验。
 */
public enum PassengerTypeEnum {

    ADULT("1", "成人"),
    CHILD("2", "儿童"),
    STUDENT("3", "学生");

    private String code;
    private String desc;

    PassengerTypeEnum(String code, String desc) {
        this.code = code;
        this.desc = desc;
    }

    public String getCode() {
        return code;
    }

    public void setCode(String code) {
        this.code = code;
    }

    public String getDesc() {
        return desc;
    }

    public void setDesc(String desc) {
        this.desc = desc;
    }

    /**
     * 提供给代码生成器生成前端枚举字典。
     */
    public static List<HashMap<String, String>> getEnumList() {
        List<HashMap<String, String>> list = new ArrayList<>();
        for (PassengerTypeEnum value : EnumSet.allOf(PassengerTypeEnum.class)) {
            HashMap<String, String> item = new HashMap<>();
            item.put("code", value.code);
            item.put("desc", value.desc);
            list.add(item);
        }
        return list;
    }
}
