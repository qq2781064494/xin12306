package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.business.domain.Train;
import com.wei.xin12306.business.domain.TrainExample;
import com.wei.xin12306.business.mapper.TrainMapper;
import com.wei.xin12306.business.req.TrainQueryReq;
import com.wei.xin12306.business.req.TrainSaveReq;
import com.wei.xin12306.business.resp.TrainQueryResp;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.resp.PageResp;
import jakarta.annotation.Resource;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.List;

@Service
public class TrainService {

    @Resource
    private TrainMapper trainMapper;

    public void save(TrainSaveReq req) {
        DateTime now = DateTime.now();
        Train train = BeanUtil.copyProperties(req, Train.class);
        if (train.getId() == null) {
            var byCode = new TrainExample();
            byCode.createCriteria().andCodeEqualTo(req.getCode());
            if (trainMapper.countByExample(byCode) > 0) {
                throw new BusinessException(BusinessExceptionEnum.BUSINESS_TRAIN_CODE_UNIQUE_ERROR);
            }
        }
        AdminRows.save(train, now, trainMapper::insert, trainMapper::updateByPrimaryKey);
    }

    public PageResp<TrainQueryResp> queryList(TrainQueryReq req) {
        TrainExample trainExample = new TrainExample();
        trainExample.setOrderByClause("code asc");

        return PageQuery.mapped(req, TrainQueryResp.class,
                () -> trainMapper.selectForDisplay(trainExample));
    }

    public void delete(Long id) {
        trainMapper.deleteByPrimaryKey(id);
    }

    @Transactional
    public List<TrainQueryResp> queryAll() {
        // 车次下拉只读响应，日批仍通过 selectAll 获取领域对象。
        return trainMapper.selectAllForDisplay();
    }

    public List<Train> selectAll() {
        TrainExample trainExample = new TrainExample();
        trainExample.setOrderByClause("code asc");
        return trainMapper.selectByExample(trainExample);
    }
}
