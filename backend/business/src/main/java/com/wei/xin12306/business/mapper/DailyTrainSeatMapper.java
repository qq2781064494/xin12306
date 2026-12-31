package com.wei.xin12306.business.mapper;

import com.wei.xin12306.business.domain.DailyTrainSeat;
import com.wei.xin12306.business.domain.DailyTrainSeatExample;
import com.wei.xin12306.business.resp.DailyTrainSeatQueryResp;
import com.wei.xin12306.business.resp.SeatSellResp;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface DailyTrainSeatMapper {
    long countByExample(DailyTrainSeatExample example);

    int deleteByExample(DailyTrainSeatExample example);

    int deleteByPrimaryKey(Long id);

    int insert(DailyTrainSeat record);

    /** 每日生成整批写入同次运行的模拟座位。 */
    int insertMany(@Param("records") List<DailyTrainSeat> records);

    int insertSelective(DailyTrainSeat record);

    List<DailyTrainSeat> selectByExample(DailyTrainSeatExample example);

    List<DailyTrainSeatQueryResp> selectForDisplay(DailyTrainSeatExample example);

    List<SeatSellResp> selectForSale(DailyTrainSeatExample example);

    DailyTrainSeat selectByPrimaryKey(Long id);

    List<DailyTrainSeat> selectFirstAvailable(@Param("date") java.util.Date date, @Param("trainCode") String trainCode,
            @Param("seatType") String seatType, @Param("position") int position, @Param("length") int length,
            @Param("excluded") List<Long> excluded, @Param("limit") int limit);

    List<DailyTrainSeat> selectFullRouteAvailable(@Param("date") java.util.Date date, @Param("trainCode") String trainCode,
            @Param("seatType") String seatType, @Param("clearBitmap") String clearBitmap, @Param("limit") int limit);

    int updateByExampleSelective(@Param("record") DailyTrainSeat record, @Param("example") DailyTrainSeatExample example);

    int updateByExample(@Param("record") DailyTrainSeat record, @Param("example") DailyTrainSeatExample example);

    int updateByPrimaryKeySelective(DailyTrainSeat record);

    /** 仅当座位售卖状态仍与选座时一致时才写入新状态。 */
    int updateSellIfMatches(@Param("id") Long id,
            @Param("expectedSell") String expectedSell,
            @Param("newSell") String newSell,
            @Param("updateTime") java.util.Date updateTime);

    int updateByPrimaryKey(DailyTrainSeat record);
}
