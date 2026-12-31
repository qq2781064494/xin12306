package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.collection.CollUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.date.DateUtil;
import cn.hutool.core.util.ObjUtil;
import com.wei.xin12306.business.domain.*;
import com.wei.xin12306.business.enums.SeatColEnum;
import com.wei.xin12306.business.mapper.DailyTrainCarriageMapper;
import com.wei.xin12306.business.req.DailyTrainCarriageQueryReq;
import com.wei.xin12306.business.req.DailyTrainCarriageSaveReq;
import com.wei.xin12306.business.resp.DailyTrainCarriageQueryResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.common.util.SnowUtil;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.Date;
import java.util.List;

@Service
public class DailyTrainCarriageService {

    private static final Logger LOG = LoggerFactory.getLogger(DailyTrainCarriageService.class);

    @Resource
    private DailyTrainCarriageMapper dailyTrainCarriageMapper;

    @Resource
    private TrainCarriageService trainCarriageService;

    public void save(DailyTrainCarriageSaveReq req) {
        DateTime now = DateTime.now();

        // 自动计算出列数和总座位数
        List<SeatColEnum> seatColEnums = SeatColEnum.getColsByType(req.getSeatType());
        req.setColCount(seatColEnums.size());
        req.setSeatCount(req.getColCount() * req.getRowCount());

        DailyTrainCarriage dailyTrainCarriage = BeanUtil.copyProperties(req, DailyTrainCarriage.class);
        AdminRows.save(dailyTrainCarriage, now, dailyTrainCarriageMapper::insert, dailyTrainCarriageMapper::updateByPrimaryKey);
    }

    public PageResp<DailyTrainCarriageQueryResp> queryList(DailyTrainCarriageQueryReq req) {
        DailyTrainCarriageExample dailyTrainCarriageExample = new DailyTrainCarriageExample();
        dailyTrainCarriageExample.setOrderByClause("date desc, train_code asc, `index` asc");
        DailyTrainCarriageExample.Criteria criteria = dailyTrainCarriageExample.createCriteria();
        if (ObjUtil.isNotNull(req.getDate())) {
            criteria.andDateEqualTo(req.getDate());
        }
        if (ObjUtil.isNotEmpty(req.getTrainCode())) {
            criteria.andTrainCodeEqualTo(req.getTrainCode());
        }

        return PageQuery.mapped(req, DailyTrainCarriageQueryResp.class,
                () -> dailyTrainCarriageMapper.selectForDisplay(dailyTrainCarriageExample));
    }

    public void delete(Long id) {
        dailyTrainCarriageMapper.deleteByPrimaryKey(id);
    }

    @Transactional
    public void genDaily(Date date, String trainCode) {
        LOG.info("生成日期【{}】车次【{}】的车厢信息开始", DateUtil.formatDate(date), trainCode);

        // 删除某日某车次的车厢信息
        DailyTrainCarriageExample dailyTrainCarriageExample = new DailyTrainCarriageExample();
        dailyTrainCarriageExample.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode);
        dailyTrainCarriageMapper.deleteByExample(dailyTrainCarriageExample);

        // 查出某车次的所有的车厢信息
        List<TrainCarriage> carriageList = trainCarriageService.selectByTrainCode(trainCode);
        if (CollUtil.isEmpty(carriageList)) {
            LOG.info("该车次没有车厢基础数据，生成该车次的车厢信息结束");
            return;
        }

        // 直接沿用模板座位数和列数，不能按当前席别定义重新计算历史编组。
        for (int from = 0; from < carriageList.size(); from += 256) {
            var part = carriageList.subList(from, Math.min(from + 256, carriageList.size()));
            var batch = new ArrayList<DailyTrainCarriage>(part.size());
            for (var template : part) {
                DateTime now = DateTime.now();
                var carriage = new DailyTrainCarriage();
                carriage.setId(SnowUtil.getSnowflakeNextId());
                carriage.setDate(date);
                carriage.setTrainCode(template.getTrainCode());
                carriage.setIndex(template.getIndex());
                carriage.setSeatType(template.getSeatType());
                carriage.setSeatCount(template.getSeatCount());
                carriage.setRowCount(template.getRowCount());
                carriage.setColCount(template.getColCount());
                carriage.setCreateTime(now);
                carriage.setUpdateTime(now);
                batch.add(carriage);
            }
            if (dailyTrainCarriageMapper.insertMany(batch) != batch.size()) {
                throw new IllegalStateException("每日车厢写入不完整");
            }
        }
        LOG.info("生成日期【{}】车次【{}】的车厢信息结束", DateUtil.formatDate(date), trainCode);
    }

    public List<DailyTrainCarriage> selectBySeatType (Date date, String trainCode, String seatType) {
        DailyTrainCarriageExample example = new DailyTrainCarriageExample();
        example.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode)
                .andSeatTypeEqualTo(seatType);
        return dailyTrainCarriageMapper.selectByExample(example);
    }
}
