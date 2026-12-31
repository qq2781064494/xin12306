package com.wei.xin12306.business.mapper;

import com.wei.xin12306.business.domain.TrainSeat;
import com.wei.xin12306.business.domain.TrainSeatExample;
import com.wei.xin12306.business.resp.TrainSeatQueryResp;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface TrainSeatMapper {
    long countByExample(TrainSeatExample example);

    int deleteByExample(TrainSeatExample example);

    int deleteByPrimaryKey(Long id);

    int insert(TrainSeat record);

    /** 仅用于整车重建；单个座位编辑仍走原 insert。 */
    int insertMany(@Param("records") List<TrainSeat> records);

    int insertSelective(TrainSeat record);

    List<TrainSeat> selectByExample(TrainSeatExample example);

    List<TrainSeatQueryResp> selectForDisplay(TrainSeatExample example);

    TrainSeat selectByPrimaryKey(Long id);

    int updateByExampleSelective(@Param("record") TrainSeat record, @Param("example") TrainSeatExample example);

    int updateByExample(@Param("record") TrainSeat record, @Param("example") TrainSeatExample example);

    int updateByPrimaryKeySelective(TrainSeat record);

    int updateByPrimaryKey(TrainSeat record);
}
