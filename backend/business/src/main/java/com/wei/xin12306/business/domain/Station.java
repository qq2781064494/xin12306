package com.wei.xin12306.business.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.util.Date;

@Getter
@Setter
public class Station implements AdminRow {
    @QueryColumn("id")
    private Long id;

    @QueryColumn("`name`")
    private String name;

    @QueryColumn("name_pinyin")
    private String namePinyin;

    @QueryColumn("name_py")
    private String namePy;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", name=" + name + ", namePinyin=" + namePinyin
                + ", namePy=" + namePy + ", createTime=" + createTime + ", updateTime=" + updateTime + "]";
    }
}