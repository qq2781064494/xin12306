package com.wei.xin12306.business.mapper.cust;

import java.util.Date;
import org.apache.ibatis.annotations.Param;

public interface SkTokenMapperCust {

    /** 按日期和车次扣减持久化令牌。 */
    int decrease(@Param("date") Date date, @Param("trainCode") String trainCode,
                 @Param("decreaseCount") int decreaseCount);
}
