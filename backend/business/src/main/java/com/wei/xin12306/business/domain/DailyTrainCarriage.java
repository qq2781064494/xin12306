package com.wei.xin12306.business.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.util.Date;

@Getter
@Setter
public class DailyTrainCarriage implements AdminRow {
    @QueryColumn("id")
    private Long id;

    @QueryColumn(value = "`date`", jdbc = QueryColumn.Jdbc.DATE)
    private Date date;

    @QueryColumn("train_code")
    private String trainCode;

    @QueryColumn("`index`")
    private Integer index;

    @QueryColumn("seat_type")
    private String seatType;

    @QueryColumn("seat_count")
    private Integer seatCount;

    @QueryColumn("`row_count`")
    private Integer rowCount;

    @QueryColumn("col_count")
    private Integer colCount;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", date=" + date + ", trainCode=" + trainCode + ", index=" + index
                + ", seatType=" + seatType + ", seatCount=" + seatCount + ", rowCount=" + rowCount
                + ", colCount=" + colCount + ", createTime=" + createTime
                + ", updateTime=" + updateTime + "]";
    }
}