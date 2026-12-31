package com.wei.xin12306.business.resp;

import lombok.Getter;
import lombok.Setter;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import com.fasterxml.jackson.databind.ser.std.ToStringSerializer;
import java.util.Date;
import com.fasterxml.jackson.annotation.JsonFormat;
import java.math.BigDecimal;

@Getter
@Setter
public class DailyTrainStationQueryResp {

    /**
     * id
     */
    @JsonSerialize(using= ToStringSerializer.class)
    private Long id;

    /**
     * 日期
     */
    @JsonFormat(pattern = "yyyy-MM-dd",timezone = "GMT+8")
    private Date date;

    /**
     * 车次编号
     */
    private String trainCode;

    /**
     * 站序
     */
    private Integer index;

    /**
     * 站名
     */
    private String name;

    /**
     * 站名拼音
     */
    private String namePinyin;

    /**
     * 进站时间
     */
    @JsonFormat(pattern = "HH:mm:ss",timezone = "GMT+8")
    private Date inTime;

    /**
     * 出站时间
     */
    @JsonFormat(pattern = "HH:mm:ss",timezone = "GMT+8")
    private Date outTime;

    /**
     * 停站时长
     */
    @JsonFormat(pattern = "HH:mm:ss",timezone = "GMT+8")
    private Date stopTime;

    /**
     * 里程（公里）|从上一站到本站的距离
     */
    private BigDecimal km;

    /**
     * 新增时间
     */
    @JsonFormat(pattern = "yyyy-MM-dd HH:mm:ss",timezone = "GMT+8")
    private Date createTime;

    /**
     * 修改时间
     */
    @JsonFormat(pattern = "yyyy-MM-dd HH:mm:ss",timezone = "GMT+8")
    private Date updateTime;

    /** Day offset relative to the original departure date. */
    private Integer arrivalDayOffset = 0;

    /** Day offset relative to the original departure date. */
    private Integer departureDayOffset = 0;

    // 日期格式只标在字段上；保留这些 setter，避免 Lombok 复制 Jackson 注解到方法。
    public void setDate(Date date) {
        this.date = date;
    }

    public void setInTime(Date inTime) {
        this.inTime = inTime;
    }

    public void setOutTime(Date outTime) {
        this.outTime = outTime;
    }

    public void setStopTime(Date stopTime) {
        this.stopTime = stopTime;
    }

    public void setCreateTime(Date createTime) {
        this.createTime = createTime;
    }

    public void setUpdateTime(Date updateTime) {
        this.updateTime = updateTime;
    }

    @Override
    public String toString() {
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", date=" + date + ", trainCode=" + trainCode + ", index=" + index
                + ", name=" + name + ", namePinyin=" + namePinyin + ", inTime=" + inTime
                + ", outTime=" + outTime + ", stopTime=" + stopTime + ", km=" + km
                + ", createTime=" + createTime + ", updateTime=" + updateTime + "]";
    }
}
