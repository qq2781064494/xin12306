package com.wei.xin12306.business.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.math.BigDecimal;
import java.util.Date;

@Getter
@Setter
public class DailyTrainStation implements AdminRow {
    @QueryColumn("id")
    private Long id;

    @QueryColumn(value = "`date`", jdbc = QueryColumn.Jdbc.DATE)
    private Date date;

    @QueryColumn("train_code")
    private String trainCode;

    @QueryColumn("`index`")
    private Integer index;

    @QueryColumn("`name`")
    private String name;

    @QueryColumn("name_pinyin")
    private String namePinyin;

    @QueryColumn(value = "in_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date inTime;

    @QueryColumn(value = "out_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date outTime;

    @QueryColumn(value = "stop_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date stopTime;

    @QueryColumn("km")
    private BigDecimal km;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    /** Day offset relative to the original departure date. */
    private Integer arrivalDayOffset = 0;

    /** Day offset relative to the original departure date. */
    private Integer departureDayOffset = 0;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", date=" + date + ", trainCode=" + trainCode + ", index=" + index
                + ", name=" + name + ", namePinyin=" + namePinyin + ", inTime=" + inTime
                + ", outTime=" + outTime + ", stopTime=" + stopTime + ", km=" + km
                + ", createTime=" + createTime + ", updateTime=" + updateTime + "]";
    }
}