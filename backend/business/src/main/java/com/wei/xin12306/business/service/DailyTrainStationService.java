package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.collection.CollUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.date.DateUtil;
import cn.hutool.core.util.ObjUtil;
import com.wei.xin12306.business.domain.DailyTrainStation;
import com.wei.xin12306.business.domain.DailyTrainStationExample;
import com.wei.xin12306.business.domain.TrainStation;
import com.wei.xin12306.business.mapper.DailyTrainStationMapper;
import com.wei.xin12306.business.req.DailyTrainStationQueryReq;
import com.wei.xin12306.business.req.DailyTrainStationSaveReq;
import com.wei.xin12306.business.resp.DailyTrainStationQueryResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.common.util.SnowUtil;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Date;
import java.util.List;

@Service
public class DailyTrainStationService {

    private static final Logger LOG = LoggerFactory.getLogger(DailyTrainStationService.class);

    @Resource
    private DailyTrainStationMapper dailyTrainStationMapper;

    @Resource
    private TrainStationService trainStationService;

    public void save(DailyTrainStationSaveReq req) {
        DateTime now = DateTime.now();
        DailyTrainStation dailyTrainStation = BeanUtil.copyProperties(req, DailyTrainStation.class);
        AdminRows.save(dailyTrainStation, now, dailyTrainStationMapper::insert, dailyTrainStationMapper::updateByPrimaryKey);
    }

    public PageResp<DailyTrainStationQueryResp> queryList(DailyTrainStationQueryReq req) {
        DailyTrainStationExample dailyTrainStationExample = new DailyTrainStationExample();
        dailyTrainStationExample.setOrderByClause("date desc, train_code asc, `index` asc");
        DailyTrainStationExample.Criteria criteria = dailyTrainStationExample.createCriteria();
        if (ObjUtil.isNotNull(req.getDate())) {
            criteria.andDateEqualTo(req.getDate());
        }
        if (ObjUtil.isNotEmpty(req.getTrainCode())) {
            criteria.andTrainCodeEqualTo(req.getTrainCode());
        }

        return PageQuery.mapped(req, DailyTrainStationQueryResp.class,
                () -> dailyTrainStationMapper.selectForDisplay(dailyTrainStationExample));
    }

    public void delete(Long id) {
        dailyTrainStationMapper.deleteByPrimaryKey(id);
    }

    @Transactional
    public void genDaily(Date date, String trainCode) {
        genDaily(date, trainCode, trainStationService.selectByTrainCode(trainCode));
    }

    // 日批传入本趟已校验的有序车站快照；单独生成时仍由上面的事务入口自行读取。
    void genDaily(Date date, String trainCode, List<TrainStation> stationList) {
        LOG.info("生成日期【{}】车次【{}】的车站信息开始", DateUtil.formatDate(date), trainCode);
        // 删除某日某车次的车站信息
        DailyTrainStationExample dailyTrainStationExample = new DailyTrainStationExample();
        dailyTrainStationExample.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode);
        dailyTrainStationMapper.deleteByExample(dailyTrainStationExample);

        if (CollUtil.isEmpty(stationList)) {
            LOG.info("该车次没有车站基础数据，生成该车次的车站信息结束");
            return;
        }

        DateTime now = DateTime.now();
        List<DailyTrainStation> batch = new java.util.ArrayList<>(256);
        for (TrainStation trainStation : stationList) {
            DailyTrainStation dailyTrainStation = BeanUtil.copyProperties(trainStation, DailyTrainStation.class);
            dailyTrainStation.setId(SnowUtil.getSnowflakeNextId());
            dailyTrainStation.setCreateTime(now);
            dailyTrainStation.setUpdateTime(now);
            dailyTrainStation.setDate(date);
            batch.add(dailyTrainStation);
            if (batch.size() == 256) {
                insertGenerationBatch(batch);
                batch.clear();
            }
        }
        if (!batch.isEmpty()) { insertGenerationBatch(batch); }
        LOG.info("生成日期【{}】车次【{}】的车站信息结束", DateUtil.formatDate(date), trainCode);
    }

    private void insertGenerationBatch(List<DailyTrainStation> batch) {
        // 经停快照和库存属于同一运行事务，批次写入失败时不留下半套时刻表。
        if (dailyTrainStationMapper.insertMany(List.copyOf(batch)) != batch.size()) {
            throw new IllegalStateException("每日经停站批量生成不完整");
        }
    }

    /**
     * 按车次查询全部车站
     */
    public long countByTrainCode(Date date, String trainCode) {
        DailyTrainStationExample example = new DailyTrainStationExample();
        example.createCriteria().andDateEqualTo(date).andTrainCodeEqualTo(trainCode);
        long stationCount = dailyTrainStationMapper.countByExample(example);
        return stationCount;
    }

    /**
     * 按车次日期查询车站列表，用于界面显示一列车经过的车站
     */
    public List<DailyTrainStationQueryResp> queryByTrain(Date date, String trainCode) {
        DailyTrainStationExample dailyTrainStationExample = new DailyTrainStationExample();
        dailyTrainStationExample.setOrderByClause("`index` asc");
        dailyTrainStationExample.createCriteria().andDateEqualTo(date).andTrainCodeEqualTo(trainCode);
        return dailyTrainStationMapper.selectForDisplay(dailyTrainStationExample);
    }
}
