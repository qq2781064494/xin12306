package com.wei.xin12306.business.mapper;

import com.wei.xin12306.business.domain.Station;
import com.wei.xin12306.business.domain.StationExample;
import com.wei.xin12306.business.resp.StationQueryResp;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface StationMapper {
    long countByExample(StationExample example);

    int deleteByExample(StationExample example);

    int deleteByPrimaryKey(Long id);

    int insert(Station record);

    int insertSelective(Station record);

    List<Station> selectByExample(StationExample example);

    List<StationQueryResp> selectForDisplay(StationExample example);

    List<StationQueryResp> selectAllForDisplay();

    Station selectByPrimaryKey(Long id);

    int updateByExampleSelective(@Param("record") Station record, @Param("example") StationExample example);

    int updateByExample(@Param("record") Station record, @Param("example") StationExample example);

    int updateByPrimaryKeySelective(Station record);

    int updateByPrimaryKey(Station record);
}
