package com.wei.xin12306.business.resp;

import lombok.Getter;
import lombok.Setter;
@Getter
@Setter
public class SeatSellResp {

    /**
     * 箱序
     */
    private Integer carriageIndex;

    /**
     * 排号|01, 02
     */
    private String row;

    /**
     * 列号|枚举[SeatColEnum]
     */
    private String col;

    /**
     * 座位类型|枚举[SeatTypeEnum]
     */
    private String seatType;

    /**
     * 售卖情况|将经过的车站用01拼接，0表示可卖，1表示已卖
     */
    private String sell;

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", carriageIndex=" + carriageIndex + ", row=" + row + ", col=" + col
                + ", seatType=" + seatType + ", sell=" + sell + "]";
    }
}
