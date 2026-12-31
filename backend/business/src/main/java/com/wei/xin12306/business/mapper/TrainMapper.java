package com.wei.xin12306.business.mapper;

import com.wei.xin12306.business.domain.Train;
import com.wei.xin12306.business.domain.TrainExample;
import com.wei.xin12306.business.resp.TrainQueryResp;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface TrainMapper {
    long countByExample(TrainExample example);

    int deleteByExample(TrainExample example);

    int deleteByPrimaryKey(Long id);

    int insert(Train record);

    int insertSelective(Train record);

    List<Train> selectByExample(TrainExample example);

    List<TrainQueryResp> selectForDisplay(TrainExample example);

    List<TrainQueryResp> selectAllForDisplay();

    Train selectByPrimaryKey(Long id);

    int updateByExampleSelective(@Param("record") Train record, @Param("example") TrainExample example);

    int updateByExample(@Param("record") Train record, @Param("example") TrainExample example);

    int updateByPrimaryKeySelective(Train record);

    int updateByPrimaryKey(Train record);
}
