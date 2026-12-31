package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.util.ObjectUtil;
import com.wei.xin12306.business.domain.TrainStation;
import com.wei.xin12306.business.domain.TrainStationExample;
import com.wei.xin12306.business.mapper.TrainStationMapper;
import com.wei.xin12306.business.req.TrainStationQueryReq;
import com.wei.xin12306.business.req.TrainStationSaveReq;
import com.wei.xin12306.business.resp.TrainStationQueryResp;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.PageQuery;
import jakarta.annotation.Resource;
import org.springframework.stereotype.Service;

import java.util.List;

@Service
public class TrainStationService {

    @Resource
    private TrainStationMapper trainStationMapper;

    public void save(TrainStationSaveReq req) {
        DateTime now = DateTime.now();
        TrainStation trainStation = BeanUtil.copyProperties(req, TrainStation.class);
        if (trainStation.getId() == null) {
            // 同一车次先报站序冲突，再报站名冲突。
            var byIndex = new TrainStationExample();
            byIndex.createCriteria().andTrainCodeEqualTo(req.getTrainCode()).andIndexEqualTo(req.getIndex());
            if (trainStationMapper.countByExample(byIndex) > 0) {
                throw new BusinessException(BusinessExceptionEnum.BUSINESS_TRAIN_STATION_INDEX_UNIQUE_ERROR);
            }
            var byName = new TrainStationExample();
            byName.createCriteria().andTrainCodeEqualTo(req.getTrainCode()).andNameEqualTo(req.getName());
            if (trainStationMapper.countByExample(byName) > 0) {
                throw new BusinessException(BusinessExceptionEnum.BUSINESS_TRAIN_STATION_NAME_UNIQUE_ERROR);
            }
        }
        AdminRows.save(trainStation, now, trainStationMapper::insert, trainStationMapper::updateByPrimaryKey);
    }

    public PageResp<TrainStationQueryResp> queryList(TrainStationQueryReq req) {
        TrainStationExample trainStationExample = new TrainStationExample();
        trainStationExample.setOrderByClause("train_code asc, `index` asc");
        TrainStationExample.Criteria criteria = trainStationExample.createCriteria();
        if (ObjectUtil.isNotEmpty(req.getTrainCode())) {
            criteria.andTrainCodeEqualTo(req.getTrainCode());
        }

        return PageQuery.mapped(req, TrainStationQueryResp.class,
                () -> trainStationMapper.selectForDisplay(trainStationExample));
    }

    public void delete(Long id) {
        trainStationMapper.deleteByPrimaryKey(id);
    }

    public List<TrainStation> selectByTrainCode(String trainCode) {
        TrainStationExample trainStationExample = new TrainStationExample();
        trainStationExample.setOrderByClause("`index` asc");
        trainStationExample.createCriteria().andTrainCodeEqualTo(trainCode);
        return trainStationMapper.selectByExample(trainStationExample);
    }
}
