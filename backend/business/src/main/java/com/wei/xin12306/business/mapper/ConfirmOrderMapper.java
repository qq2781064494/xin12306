package com.wei.xin12306.business.mapper;

import com.wei.xin12306.business.domain.ConfirmOrder;
import com.wei.xin12306.business.domain.ConfirmOrderExample;
import com.wei.xin12306.business.resp.ConfirmOrderQueryResp;
import java.util.List;
import org.apache.ibatis.annotations.Param;

public interface ConfirmOrderMapper {
    /** Skip delayed poison orders without starving later work on the same train. */
    List<ConfirmOrder> selectPendingWork(@Param("date") java.util.Date date, @Param("trainCode") String trainCode);
    long countByExample(ConfirmOrderExample example);

    int deleteByExample(ConfirmOrderExample example);

    int deleteByPrimaryKey(Long id);

    int insert(ConfirmOrder record);

    int insertSelective(ConfirmOrder record);

    List<ConfirmOrder> selectByExampleWithBLOBs(ConfirmOrderExample example);

    List<ConfirmOrder> selectByExample(ConfirmOrderExample example);

    List<ConfirmOrderQueryResp> selectForDisplay(ConfirmOrderExample example);

    ConfirmOrder selectByPrimaryKey(Long id);

    int updateByExampleSelective(@Param("record") ConfirmOrder record, @Param("example") ConfirmOrderExample example);

    int updateByExampleWithBLOBs(@Param("record") ConfirmOrder record, @Param("example") ConfirmOrderExample example);

    int updateByExample(@Param("record") ConfirmOrder record, @Param("example") ConfirmOrderExample example);

    int updateByPrimaryKeySelective(ConfirmOrder record);

    /** 仅允许一个消费者把初始订单原子认领为处理中。 */
    int claimForProcessing(@Param("id") Long id, @Param("updateTime") java.util.Date updateTime);

    /** 仅允许当前处理中订单进入终态，防止迟到消费者覆盖终态。 */
    int updateStatusFromPending(@Param("id") Long id, @Param("status") String status,
            @Param("updateTime") java.util.Date updateTime);

    int updateByPrimaryKeyWithBLOBs(ConfirmOrder record);

    int updateByPrimaryKey(ConfirmOrder record);
}
