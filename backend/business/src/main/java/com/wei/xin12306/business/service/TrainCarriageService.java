package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.util.ObjectUtil;
import com.wei.xin12306.business.domain.TrainCarriage;
import com.wei.xin12306.business.domain.TrainCarriageExample;
import com.wei.xin12306.business.enums.SeatColEnum;
import com.wei.xin12306.business.mapper.TrainCarriageMapper;
import com.wei.xin12306.business.req.TrainCarriageQueryReq;
import com.wei.xin12306.business.req.TrainCarriageSaveReq;
import com.wei.xin12306.business.resp.TrainCarriageQueryResp;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.PageQuery;
import jakarta.annotation.Resource;
import org.springframework.stereotype.Service;

import java.util.List;

@Service
public class TrainCarriageService {

    @Resource
    private TrainCarriageMapper trainCarriageMapper;

    public void save(TrainCarriageSaveReq req) {
        DateTime now = DateTime.now();

        // 自动计算出列数和总座位数
        List<SeatColEnum> seatColEnums = SeatColEnum.getColsByType(req.getSeatType());
        req.setColCount(seatColEnums.size());
        req.setSeatCount(req.getColCount() * req.getRowCount());

        TrainCarriage trainCarriage = BeanUtil.copyProperties(req, TrainCarriage.class);
        if (trainCarriage.getId() == null) {
            var byIndex = new TrainCarriageExample();
            byIndex.createCriteria().andTrainCodeEqualTo(req.getTrainCode()).andIndexEqualTo(req.getIndex());
            if (trainCarriageMapper.countByExample(byIndex) > 0) {
                throw new BusinessException(BusinessExceptionEnum.BUSINESS_TRAIN_CARRIAGE_INDEX_UNIQUE_ERROR);
            }
        }
        AdminRows.save(trainCarriage, now, trainCarriageMapper::insert, trainCarriageMapper::updateByPrimaryKey);
    }

    public PageResp<TrainCarriageQueryResp> queryList(TrainCarriageQueryReq req) {
        TrainCarriageExample trainCarriageExample = new TrainCarriageExample();
        trainCarriageExample.setOrderByClause("train_code asc, `index` asc");
        TrainCarriageExample.Criteria criteria = trainCarriageExample.createCriteria();
        if (ObjectUtil.isNotEmpty(req.getTrainCode())) {
            criteria.andTrainCodeEqualTo(req.getTrainCode());
        }

        return PageQuery.mapped(req, TrainCarriageQueryResp.class,
                () -> trainCarriageMapper.selectForDisplay(trainCarriageExample));
    }

    public void delete(Long id) {
        trainCarriageMapper.deleteByPrimaryKey(id);
    }

    public List<TrainCarriage> selectByTrainCode(String trainCode) {
        TrainCarriageExample trainCarriageExample = new TrainCarriageExample();
        trainCarriageExample.setOrderByClause("`index` asc");
        TrainCarriageExample.Criteria criteria = trainCarriageExample.createCriteria();
        criteria.andTrainCodeEqualTo(trainCode);
        return trainCarriageMapper.selectByExample(trainCarriageExample);
    }

    /** 完整时刻表预录入后，日批为尚未配置编组的车次自动创建模拟车厢。 */
    public void ensureSimulatedCarriages(com.wei.xin12306.business.domain.Train train) {
        if (!selectByTrainCode(train.getCode()).isEmpty()) { return; }
        boolean highSpeed = java.util.Set.of("G", "D", "C").contains(train.getType());
        addSimulatedCarriage(train.getCode(), 1, highSpeed ? "2" : "5", 8);
        if (highSpeed) { addSimulatedCarriage(train.getCode(), 2, "1", 4); }
    }

    private void addSimulatedCarriage(String trainCode, int index, String seatType, int rows) {
        var request = new TrainCarriageSaveReq();
        request.setTrainCode(trainCode);
        request.setIndex(index);
        request.setSeatType(seatType);
        request.setRowCount(rows);
        // save 沿用席别列定义计算座位数，确保模拟编组和后续生成的物理座位一致。
        save(request);
    }
}
