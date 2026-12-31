package com.wei.xin12306.business.req;

import lombok.Getter;
import lombok.Setter;
import com.fasterxml.jackson.annotation.JsonFormat;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;

import java.math.BigDecimal;
import java.util.Date;

@Getter
@Setter
public class DailyTrainStationSaveReq {

    /**
     * id
     */
    private Long id;

    /**
     * 日期
     */
    @JsonFormat(pattern = "yyyy-MM-dd",timezone = "GMT+8")
    @NotNull(message = "【日期】不能为空")
    private Date date;

    /**
     * 车次编号
     */
    @NotBlank(message = "【车次编号】不能为空")
    private String trainCode;

    /**
     * 站序
     */
    @NotNull(message = "【站序】不能为空")
    private Integer index;

    /**
     * 站名
     */
    @NotBlank(message = "【站名】不能为空")
    private String name;

    /**
     * 站名拼音
     */
    @NotBlank(message = "【站名拼音】不能为空")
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
    @NotNull
    @jakarta.validation.constraints.Min(0)
    @jakarta.validation.constraints.Max(14)
    private Integer arrivalDayOffset = 0;

    /** Day offset relative to the original departure date. */
    @NotNull
    @jakarta.validation.constraints.Min(0)
    @jakarta.validation.constraints.Max(14)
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
