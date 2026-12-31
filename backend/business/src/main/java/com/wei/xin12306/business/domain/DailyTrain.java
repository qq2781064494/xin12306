package com.wei.xin12306.business.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.util.Date;

@Getter
@Setter
public class DailyTrain implements AdminRow {
    @QueryColumn("id")
    private Long id;

    @QueryColumn(value = "`date`", jdbc = QueryColumn.Jdbc.DATE)
    private Date date;

    @QueryColumn("code")
    private String code;

    @QueryColumn("`type`")
    private String type;

    @QueryColumn("`start`")
    private String start;

    @QueryColumn("start_pinyin")
    private String startPinyin;

    @QueryColumn(value = "start_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date startTime;

    @QueryColumn("`end`")
    private String end;

    @QueryColumn("end_pinyin")
    private String endPinyin;

    @QueryColumn(value = "end_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date endTime;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", date=" + date + ", code=" + code + ", type=" + type
                + ", start=" + start + ", startPinyin=" + startPinyin + ", startTime=" + startTime
                + ", end=" + end + ", endPinyin=" + endPinyin + ", endTime=" + endTime
                + ", createTime=" + createTime + ", updateTime=" + updateTime + "]";
    }
}