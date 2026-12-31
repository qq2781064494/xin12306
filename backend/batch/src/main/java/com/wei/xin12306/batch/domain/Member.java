package com.wei.xin12306.batch.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
@Getter
@Setter
public class Member {
    @QueryColumn("id")
    private Long id;

    @QueryColumn("mobile")
    private String mobile;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", mobile=" + mobile + "]";
    }
}