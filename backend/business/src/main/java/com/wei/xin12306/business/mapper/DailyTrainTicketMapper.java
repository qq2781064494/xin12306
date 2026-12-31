package com.wei.xin12306.business.mapper;

import com.wei.xin12306.business.domain.DailyTrainTicket;
import com.wei.xin12306.business.domain.DailyTrainTicketExample;
import com.wei.xin12306.business.resp.DailyTrainTicketQueryResp;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface DailyTrainTicketMapper {
    long countByExample(DailyTrainTicketExample example);

    int deleteByExample(DailyTrainTicketExample example);

    int deleteByPrimaryKey(Long id);

    int insert(DailyTrainTicket record);

    /** 每日生成按有界批次写入，避免每个车站区间各执行一次SQL。 */
    int insertMany(@Param("records") List<DailyTrainTicket> records);

    int insertSelective(DailyTrainTicket record);

    List<DailyTrainTicket> selectByExample(DailyTrainTicketExample example);

    List<DailyTrainTicketQueryResp> selectAcrossDays(@Param("example") DailyTrainTicketExample example,
                                           @Param("train") boolean train);

    // 无筛选首页与后续页共用同一条定位票号的语句。
    default List<DailyTrainTicketQueryResp> firstPage(int last, int size) {
        return pageById(null, (long) last, 0, size);
    }

    List<DailyTrainTicketQueryResp> pageById(@Param("example") DailyTrainTicketExample example,
            @Param("last") Long last, @Param("offset") long offset, @Param("size") int size);

    DailyTrainTicket selectByPrimaryKey(Long id);

    int updateByExampleSelective(@Param("record") DailyTrainTicket record, @Param("example") DailyTrainTicketExample example);

    int updateByExample(@Param("record") DailyTrainTicket record, @Param("example") DailyTrainTicketExample example);

    int updateByPrimaryKeySelective(DailyTrainTicket record);

    int updateByPrimaryKey(DailyTrainTicket record);
}
