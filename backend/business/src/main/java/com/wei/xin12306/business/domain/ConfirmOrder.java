package com.wei.xin12306.business.domain;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.criteria.QueryColumn;
import java.util.Date;

@Getter
@Setter
public class ConfirmOrder implements AdminRow {
    @QueryColumn("id")
    private Long id;

    @QueryColumn("member_id")
    private Long memberId;

    @QueryColumn(value = "`date`", jdbc = QueryColumn.Jdbc.DATE)
    private Date date;

    @QueryColumn("train_code")
    private String trainCode;

    @QueryColumn("`start`")
    private String start;

    @QueryColumn("`end`")
    private String end;

    @QueryColumn("daily_train_ticket_id")
    private Long dailyTrainTicketId;

    @QueryColumn("`status`")
    private String status;

    @QueryColumn("create_time")
    private Date createTime;

    @QueryColumn("update_time")
    private Date updateTime;

    private String tickets;

    // JSON keyed by quota shard number. Null and an empty map use legacy admission accounting.
    private String admissionShares;

    @Override
    public String toString() {
        // 保留原有日志字段，分片分摊仅用于事务内部。
        return getClass().getSimpleName() + " [Hash = " + hashCode()
                + ", id=" + id + ", memberId=" + memberId + ", date=" + date
                + ", trainCode=" + trainCode + ", start=" + start + ", end=" + end
                + ", dailyTrainTicketId=" + dailyTrainTicketId + ", status=" + status
                + ", createTime=" + createTime + ", updateTime=" + updateTime + ", tickets=" + tickets + "]";
    }
}
