package com.wei.xin12306.business.mapper;

import com.wei.xin12306.business.domain.DailyTrainCarriage;
import com.wei.xin12306.business.domain.DailyTrainCarriageExample;
import com.wei.xin12306.business.resp.DailyTrainCarriageQueryResp;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface DailyTrainCarriageMapper {
    long countByExample(DailyTrainCarriageExample example);

    int deleteByExample(DailyTrainCarriageExample example);

    int deleteByPrimaryKey(Long id);

    int insert(DailyTrainCarriage record);

    /** 日批按模板车厢顺序写入，调用者核对实际写入行数。 */
    int insertMany(@Param("records") List<DailyTrainCarriage> records);

    int insertSelective(DailyTrainCarriage record);

    List<DailyTrainCarriage> selectByExample(DailyTrainCarriageExample example);

    List<DailyTrainCarriageQueryResp> selectForDisplay(DailyTrainCarriageExample example);

    DailyTrainCarriage selectByPrimaryKey(Long id);

    int updateByExampleSelective(@Param("record") DailyTrainCarriage record, @Param("example") DailyTrainCarriageExample example);

    int updateByExample(@Param("record") DailyTrainCarriage record, @Param("example") DailyTrainCarriageExample example);

    int updateByPrimaryKeySelective(DailyTrainCarriage record);

    int updateByPrimaryKey(DailyTrainCarriage record);
}
