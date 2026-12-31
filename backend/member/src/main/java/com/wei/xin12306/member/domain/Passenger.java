package com.wei.xin12306.member.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.util.Date;

@Getter
@Setter
public class Passenger {
    @QueryColumn("id")
    private Long id;

    @QueryColumn("member_id")
    private Long memberId;

    @QueryColumn("`name`")
    private String name;

    @QueryColumn("id_card")
    private String idCard;

    @QueryColumn("`type`")
    private String type;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", memberId=" + memberId + ", name=" + name + ", idCard=" + idCard
                + ", type=" + type + ", createTime=" + createTime + ", updateTime=" + updateTime + "]";
    }
}