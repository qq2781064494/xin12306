package com.wei.xin12306.business.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.util.Date;

@Getter
@Setter
public class DailyTrainSeat implements Cloneable, AdminRow {
    /** 选座只替换副本的售卖位图和旧值；共享的日期对象只读。 */
    public DailyTrainSeat copy() {
        try {
            return (DailyTrainSeat) super.clone();
        } catch (CloneNotSupportedException impossible) {
            throw new AssertionError(impossible);
        }
    }

    @QueryColumn("id")
    private Long id;

    @QueryColumn(value = "`date`", jdbc = QueryColumn.Jdbc.DATE)
    private Date date;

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

    @QueryColumn("sell")
    private String sell;

    // 仅在出票流程暂存选座时的旧值，用于条件更新，不映射到数据库列。
    private String sellBeforeUpdate;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    @Override
    public String toString() {
        // 保留原有日志字段，更新前的位图仅用于事务内部。
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", date=" + date + ", trainCode=" + trainCode
                + ", carriageIndex=" + carriageIndex + ", row=" + row + ", col=" + col
                + ", seatType=" + seatType + ", carriageSeatIndex=" + carriageSeatIndex
                + ", sell=" + sell + ", createTime=" + createTime + ", updateTime=" + updateTime + "]";
    }
}
