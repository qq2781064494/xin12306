package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.collection.CollUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.date.DateUtil;
import cn.hutool.core.util.ObjectUtil;
import cn.hutool.core.util.StrUtil;
import com.wei.xin12306.business.domain.*;
import com.wei.xin12306.business.req.SeatSellReq;
import com.wei.xin12306.business.resp.SeatSellResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.common.util.SnowUtil;
import com.wei.xin12306.business.mapper.DailyTrainSeatMapper;
import com.wei.xin12306.business.req.DailyTrainSeatQueryReq;
import com.wei.xin12306.business.req.DailyTrainSeatSaveReq;
import com.wei.xin12306.business.resp.DailyTrainSeatQueryResp;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

@Service
public class DailyTrainSeatService {

    private static final Logger LOG = LoggerFactory.getLogger(DailyTrainSeatService.class);

    @Resource
    private DailyTrainSeatMapper dailyTrainSeatMapper;

    @Resource
    private TrainSeatService trainSeatService;

    @Resource
    private TrainStationService trainStationService;

    public void save(DailyTrainSeatSaveReq req) {
        DateTime now = DateTime.now();
        DailyTrainSeat dailyTrainSeat = BeanUtil.copyProperties(req, DailyTrainSeat.class);
        AdminRows.save(dailyTrainSeat, now, dailyTrainSeatMapper::insert, dailyTrainSeatMapper::updateByPrimaryKey);
    }

    public PageResp<DailyTrainSeatQueryResp> queryList(DailyTrainSeatQueryReq req) {
        DailyTrainSeatExample dailyTrainSeatExample = new DailyTrainSeatExample();
        dailyTrainSeatExample.setOrderByClause("date desc, train_code asc, carriage_index asc, carriage_seat_index asc");
        DailyTrainSeatExample.Criteria criteria = dailyTrainSeatExample.createCriteria();
        if (ObjectUtil.isNotEmpty(req.getTrainCode())) {
            criteria.andTrainCodeEqualTo(req.getTrainCode());
        }

        return PageQuery.mapped(req, DailyTrainSeatQueryResp.class,
                () -> dailyTrainSeatMapper.selectForDisplay(dailyTrainSeatExample));
    }

    public void delete(Long id) {
        dailyTrainSeatMapper.deleteByPrimaryKey(id);
    }

    @Transactional
    public void genDaily(Date date, String trainCode) {
        genDaily(date, trainCode, trainStationService.selectByTrainCode(trainCode).size(),
                trainSeatService.selectByTrainCode(trainCode));
    }

    // 日批和单独生成共用同一套批量写入和受影响行数检查。
    Map<String, Integer> genDaily(Date date, String trainCode, int stationCount, List<TrainSeat> seatList) {
        LOG.info("生成日期【{}】车次【{}】的座位信息开始", DateUtil.formatDate(date), trainCode);
        // 删除某日某车次的座位信息
        DailyTrainSeatExample dailyTrainSeatExample = new DailyTrainSeatExample();
        dailyTrainSeatExample.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode);
        dailyTrainSeatMapper.deleteByExample(dailyTrainSeatExample);

        // 区间终点是位图的排他下标，长度必须覆盖完整站数。
        String sell = "0".repeat(stationCount);
        if (CollUtil.isEmpty(seatList)) {
            LOG.info("该车次没有座位基础数据，生成该车次的座位信息结束");
            return Map.of();
        }

        DateTime now = DateTime.now();
        List<DailyTrainSeat> batch = new java.util.ArrayList<>(256);
        // 只统计本趟实际写入的席别；任一批短写都会抛错，不向后续库存步骤返回部分计数。
        var counts = new HashMap<String, Integer>();
        for (TrainSeat trainSeat : seatList) {
            // 模板只提供物理座位六个字段；主键、日期、位图和时间戳属于本次运行。
            DailyTrainSeat dailyTrainSeat = new DailyTrainSeat();
            dailyTrainSeat.setTrainCode(trainSeat.getTrainCode());
            dailyTrainSeat.setCarriageIndex(trainSeat.getCarriageIndex());
            dailyTrainSeat.setCarriageSeatIndex(trainSeat.getCarriageSeatIndex());
            dailyTrainSeat.setRow(trainSeat.getRow());
            dailyTrainSeat.setCol(trainSeat.getCol());
            dailyTrainSeat.setSeatType(trainSeat.getSeatType());
            dailyTrainSeat.setId(SnowUtil.getSnowflakeNextId());
            dailyTrainSeat.setCreateTime(now);
            dailyTrainSeat.setUpdateTime(now);
            dailyTrainSeat.setDate(date);
            dailyTrainSeat.setSell(sell);
            batch.add(dailyTrainSeat);
            counts.merge(dailyTrainSeat.getSeatType(), 1, Integer::sum);
            if (batch.size() == 256) {
                insertGenerationBatch(batch);
                batch.clear();
            }
        }
        if (!batch.isEmpty()) { insertGenerationBatch(batch); }
        LOG.info("生成日期【{}】车次【{}】的座位信息结束", DateUtil.formatDate(date), trainCode);
        return counts;
    }

    private void insertGenerationBatch(List<DailyTrainSeat> batch) {
        // 大样本每天重复生成时，按有界批次落库并核对完整性。
        if (dailyTrainSeatMapper.insertMany(List.copyOf(batch)) != batch.size()) {
            throw new IllegalStateException("每日座位批量生成不完整");
        }
    }

    public int countSeat(Date date, String trainCode) {
        return countSeat(date, trainCode, null);
    }

    public int countSeat(Date date, String trainCode, String seatType) {
        DailyTrainSeatExample example = new DailyTrainSeatExample();
        DailyTrainSeatExample.Criteria criteria = example.createCriteria();
        criteria.andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode);
        if (StrUtil.isNotBlank(seatType)) {
            criteria.andSeatTypeEqualTo(seatType);
        }
        long l = dailyTrainSeatMapper.countByExample(example);
        // Counts feed both inventory and token initialization; an empty train must have a zero budget.
        return (int) l;
    }

    public List<DailyTrainSeat> selectFirstAvailable(Date date, String trainCode, String seatType,
                                                    int start, int end, List<Long> excluded) {
        // SQL substring starts at one, whereas the stored bitmap is sliced with zero-based Java indices.
        return dailyTrainSeatMapper.selectFirstAvailable(date, trainCode, seatType, start + 1, end - start, excluded, 1);
    }

    public List<DailyTrainSeat> selectByCarriage(Date date, String trainCode, Integer carriageIndex) {
        DailyTrainSeatExample example = new DailyTrainSeatExample();
        example.setOrderByClause("carriage_seat_index asc");
        example.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode)
                .andCarriageIndexEqualTo(carriageIndex);
        return dailyTrainSeatMapper.selectByExample(example);
    }

    /**
     * 查询某日某车次的所有座位
     */
    public List<SeatSellResp> querySeatSell(SeatSellReq req) {
        Date date = req.getDate();
        String trainCode = req.getTrainCode();
        LOG.info("查询日期【{}】车次【{}】的座位销售信息", DateUtil.formatDate(date), trainCode);
        DailyTrainSeatExample dailyTrainSeatExample = new DailyTrainSeatExample();
        dailyTrainSeatExample.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode);
        return dailyTrainSeatMapper.selectForSale(dailyTrainSeatExample);
    }
}
