package com.wei.xin12306.business.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.util.Date;

@Getter
@Setter
public class TrainSeat implements AdminRow {
    @QueryColumn("id")
    private Long id;

    @QueryColumn("train_code")
    private String trainCode;

    @QueryColumn("carriage_index")
    private Integer carriageIndex;

    @QueryColumn("`row`")
    private String row;

    @QueryColumn("col")
    private String col;

    @QueryColumn("seat_type")
    private String seatType;

    @QueryColumn("carriage_seat_index")
    private Integer carriageSeatIndex;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", trainCode=" + trainCode + ", carriageIndex=" + carriageIndex
                + ", row=" + row + ", col=" + col + ", seatType=" + seatType
                + ", carriageSeatIndex=" + carriageSeatIndex + ", createTime=" + createTime
                + ", updateTime=" + updateTime + "]";
    }
}