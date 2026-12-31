package com.wei.xin12306.criteria;

import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;

/** 只有显式映射的字段能生成查询条件；列名保留原 Mapper 的反引号。 */
@Target(ElementType.FIELD)
@Retention(RetentionPolicy.SOURCE)
public @interface QueryColumn {
    String value();
    Jdbc jdbc() default Jdbc.DEFAULT;
    /** 历史乘车日期只开放等值和为空两种条件。 */
    boolean equalityOrNullOnly() default false;

    // java.util.Date 在 MyBatis 中还可能表示时间戳，不能一律去掉时分秒。
    enum Jdbc { DEFAULT, DATE, TIME }
}
