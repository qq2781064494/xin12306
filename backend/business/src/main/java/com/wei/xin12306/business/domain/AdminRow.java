package com.wei.xin12306.business.domain;

import java.util.Date;

/** 仅描述管理端普通保存所需的属性，沿用各实体已有的访问器。 */
public interface AdminRow {
    Long getId();
    void setId(Long id);
    void setCreateTime(Date value);
    void setUpdateTime(Date value);
}
