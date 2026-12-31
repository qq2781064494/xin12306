package com.wei.xin12306.business.mapper.cust;

import com.wei.xin12306.business.resp.SkTokenQueryResp;

import java.util.Date;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface SkTokenMapperCust {

    /** 读取管理页展示额度，不写回持久化主表。 */
    List<SkTokenQueryResp> selectPage();

    /** 按日期和车次扣减持久化令牌。 */
    int decrease(@Param("date") Date date, @Param("trainCode") String trainCode,
                 @Param("decreaseCount") int decreaseCount);
}
