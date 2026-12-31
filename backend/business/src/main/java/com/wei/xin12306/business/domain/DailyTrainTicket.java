package com.wei.xin12306.business.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.math.BigDecimal;
import java.util.Date;

@Getter
@Setter
public class DailyTrainTicket implements AdminRow {
    @QueryColumn("id")
    private Long id;

    @QueryColumn(value = "`date`", jdbc = QueryColumn.Jdbc.DATE)
    private Date date;

    @QueryColumn("train_code")
    private String trainCode;

    @QueryColumn("`start`")
    private String start;

    @QueryColumn("start_pinyin")
    private String startPinyin;

    @QueryColumn(value = "start_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date startTime;

    @QueryColumn("start_index")
    private Integer startIndex;

    @QueryColumn("`end`")
    private String end;

    @QueryColumn("end_pinyin")
    private String endPinyin;

    @QueryColumn(value = "end_time", jdbc = QueryColumn.Jdbc.TIME)
    private Date endTime;

    @QueryColumn("end_index")
    private Integer endIndex;

    @QueryColumn("ydz")
    private Integer ydz;

    @QueryColumn("ydz_price")
    private BigDecimal ydzPrice;

    @QueryColumn("edz")
    private Integer edz;

    @QueryColumn("edz_price")
    private BigDecimal edzPrice;

    @QueryColumn("rw")
    private Integer rw;

    @QueryColumn("rw_price")
    private BigDecimal rwPrice;

    @QueryColumn("yw")
    private Integer yw;

    @QueryColumn("yw_price")
    private BigDecimal ywPrice;

    /** 硬座独立库存，不能与二等座合并扣减。 */
    private Integer yz;
    private BigDecimal yzPrice;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    /** Actual local travel date; inventory remains keyed by the original train date. */
    @QueryColumn(value = "departure_date", jdbc = QueryColumn.Jdbc.DATE, equalityOrNullOnly = true)
    private Date departureDate;

    /** Actual local travel date; inventory remains keyed by the original train date. */
    private Date arrivalDate;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", date=" + date + ", trainCode=" + trainCode + ", start=" + start
                + ", startPinyin=" + startPinyin + ", startTime=" + startTime
                + ", startIndex=" + startIndex + ", end=" + end + ", endPinyin=" + endPinyin
                + ", endTime=" + endTime + ", endIndex=" + endIndex + ", ydz=" + ydz
                + ", ydzPrice=" + ydzPrice + ", edz=" + edz + ", edzPrice=" + edzPrice + ", rw=" + rw
                + ", rwPrice=" + rwPrice + ", yw=" + yw + ", ywPrice=" + ywPrice
                + ", createTime=" + createTime + ", updateTime=" + updateTime + "]";
    }
}
