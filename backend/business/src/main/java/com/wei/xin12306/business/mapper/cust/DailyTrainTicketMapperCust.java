package com.wei.xin12306.business.mapper.cust;

import java.util.Date;
import org.apache.ibatis.annotations.Param;

public interface DailyTrainTicketMapperCust {

    /** 锁定全部受影响区间，防止部分区间扣减后仍被当作成功。 */
    java.util.List<Integer> lockAffected(@Param("date") Date date,
            @Param("trainCode") String trainCode, @Param("seatTypeCode") String seatTypeCode,
            @Param("minStartIndex") Integer minStartIndex, @Param("maxStartIndex") Integer maxStartIndex,
            @Param("minEndIndex") Integer minEndIndex, @Param("maxEndIndex") Integer maxEndIndex);

    /** 按售票区间扣减余票，SQL 统一维护在 XML 中。 */
    int updateCountBySell(@Param("date") Date date,
            @Param("trainCode") String trainCode,
            @Param("seatTypeCode") String seatTypeCode,
            @Param("minStartIndex") Integer minStartIndex,
            @Param("maxStartIndex") Integer maxStartIndex,
            @Param("minEndIndex") Integer minEndIndex,
            @Param("maxEndIndex") Integer maxEndIndex);
}
