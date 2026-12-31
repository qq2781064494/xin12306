package com.wei.xin12306.business.mapper;

import com.wei.xin12306.business.domain.DailyTrainStation;
import com.wei.xin12306.business.domain.DailyTrainStationExample;
import com.wei.xin12306.business.resp.DailyTrainStationQueryResp;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface DailyTrainStationMapper {
    long countByExample(DailyTrainStationExample example);

    int deleteByExample(DailyTrainStationExample example);

    int deleteByPrimaryKey(Long id);

    int insert(DailyTrainStation record);

    /** 批量保存经停快照，包括到达和出发各自的跨天天数。 */
    int insertMany(@Param("records") List<DailyTrainStation> records);

    int insertSelective(DailyTrainStation record);

    List<DailyTrainStation> selectByExample(DailyTrainStationExample example);

    List<DailyTrainStationQueryResp> selectForDisplay(DailyTrainStationExample example);

    DailyTrainStation selectByPrimaryKey(Long id);

    int updateByExampleSelective(@Param("record") DailyTrainStation record, @Param("example") DailyTrainStationExample example);

    int updateByExample(@Param("record") DailyTrainStation record, @Param("example") DailyTrainStationExample example);

    int updateByPrimaryKeySelective(DailyTrainStation record);

    int updateByPrimaryKey(DailyTrainStation record);
}
