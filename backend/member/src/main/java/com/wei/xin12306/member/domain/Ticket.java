package com.wei.xin12306.member.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.util.Date;

@Getter
@Setter
public class Ticket {
    @QueryColumn("id")
    private Long id;

    @QueryColumn("member_id")
    private Long memberId;

    @QueryColumn("passenger_id")
    private Long passengerId;

    @QueryColumn("passenger_name")
    private String passengerName;

    @QueryColumn(value = "train_date", jdbc = QueryColumn.Jdbc.DATE)
    private Date trainDate;

    @QueryColumn("train_code")
    private String trainCode;

    @QueryColumn("carriage_index")
    private Integer carriageIndex;

    @QueryColumn("seat_row")
    private String seatRow;

    @QueryColumn("seat_col")
    private String seatCol;

    @QueryColumn("start_station")
    private String startStation;

    @QueryColumn(value = "start_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date startTime;

    @QueryColumn("end_station")
    private String endStation;

    @QueryColumn(value = "end_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date endTime;

    @QueryColumn("seat_type")
    private String seatType;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    /** Actual local travel date; inventory remains keyed by the original train date. */
    private Date departureDate;

    /** Actual local travel date; inventory remains keyed by the original train date. */
    private Date arrivalDate;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", memberId=" + memberId + ", passengerId=" + passengerId
                + ", passengerName=" + passengerName + ", trainDate=" + trainDate
                + ", trainCode=" + trainCode + ", carriageIndex=" + carriageIndex
                + ", seatRow=" + seatRow + ", seatCol=" + seatCol + ", startStation=" + startStation
                + ", startTime=" + startTime + ", endStation=" + endStation + ", endTime=" + endTime
                + ", seatType=" + seatType + ", createTime=" + createTime
                + ", updateTime=" + updateTime + "]";
    }
}