package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.util.ObjectUtil;
import cn.hutool.core.util.StrUtil;
import com.wei.xin12306.business.domain.TrainCarriage;
import com.wei.xin12306.business.domain.TrainSeat;
import com.wei.xin12306.business.domain.TrainSeatExample;
import com.wei.xin12306.business.enums.SeatColEnum;
import com.wei.xin12306.business.mapper.TrainSeatMapper;
import com.wei.xin12306.business.req.TrainSeatQueryReq;
import com.wei.xin12306.business.req.TrainSeatSaveReq;
import com.wei.xin12306.business.resp.TrainSeatQueryResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.common.util.SnowUtil;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.List;

@Service
public class TrainSeatService {

    private static final Logger LOG = LoggerFactory.getLogger(TrainSeatService.class);

    @Resource
    private TrainSeatMapper trainSeatMapper;

    @Resource
    private TrainCarriageService trainCarriageService;

    public void save(TrainSeatSaveReq req) {
        DateTime now = DateTime.now();
        TrainSeat trainSeat = BeanUtil.copyProperties(req, TrainSeat.class);
        AdminRows.save(trainSeat, now, trainSeatMapper::insert, trainSeatMapper::updateByPrimaryKey);
    }

    public PageResp<TrainSeatQueryResp> queryList(TrainSeatQueryReq req) {
        TrainSeatExample trainSeatExample = new TrainSeatExample();
        trainSeatExample.setOrderByClause("train_code asc, carriage_index asc, carriage_seat_index asc");
        TrainSeatExample.Criteria criteria = trainSeatExample.createCriteria();
        if (ObjectUtil.isNotEmpty(req.getTrainCode())) {
            criteria.andTrainCodeEqualTo(req.getTrainCode());
        }

        return PageQuery.mapped(req, TrainSeatQueryResp.class,
                () -> trainSeatMapper.selectForDisplay(trainSeatExample));
    }

    public void delete(Long id) {
        trainSeatMapper.deleteByPrimaryKey(id);
    }

    @Transactional
    public void genTrainSeat(String trainCode) {
        DateTime now = DateTime.now();
        // 清空当前车次下的所有的座位记录
        TrainSeatExample trainSeatExample = new TrainSeatExample();
        TrainSeatExample.Criteria criteria = trainSeatExample.createCriteria();
        criteria.andTrainCodeEqualTo(trainCode);
        trainSeatMapper.deleteByExample(trainSeatExample);

        // 查找当前车次下的所有的车厢
        List<TrainCarriage> carriageList = trainCarriageService.selectByTrainCode(trainCode);
        LOG.info("当前车次下的车厢数：{}", carriageList.size());

        // 批次可以跨车厢和排；座序只在换车厢时重置，列顺序仍由席别定义。
        var batch = new ArrayList<TrainSeat>(256);
        for (var carriage : carriageList) {
            var columns = SeatColEnum.getColsByType(carriage.getSeatType());
            int seatIndex = 1;
            for (int row = 1; row <= carriage.getRowCount(); row++) {
                String rowNumber = StrUtil.fillBefore(String.valueOf(row), '0', 2);
                for (var column : columns) {
                    TrainSeat trainSeat = new TrainSeat();
                    trainSeat.setId(SnowUtil.getSnowflakeNextId());
                    trainSeat.setTrainCode(trainCode);
                    trainSeat.setCarriageIndex(carriage.getIndex());
                    trainSeat.setRow(rowNumber);
                    trainSeat.setCol(column.getCode());
                    trainSeat.setSeatType(carriage.getSeatType());
                    trainSeat.setCarriageSeatIndex(seatIndex++);
                    trainSeat.setCreateTime(now);
                    trainSeat.setUpdateTime(now);
                    batch.add(trainSeat);
                    if (batch.size() == 256) { insertSeats(batch); }
                }
            }
        }
        if (!batch.isEmpty()) { insertSeats(batch); }
    }

    private void insertSeats(List<TrainSeat> batch) {
        // 任一批没有完整落库，连同原模板删除一并回滚。
        if (trainSeatMapper.insertMany(List.copyOf(batch)) != batch.size()) {
            throw new IllegalStateException("模板座位写入不完整");
        }
        batch.clear();
    }

    public List<TrainSeat> selectByTrainCode(String trainCode) {
        TrainSeatExample trainSeatExample = new TrainSeatExample();
        trainSeatExample.setOrderByClause("`id` asc");
        TrainSeatExample.Criteria criteria = trainSeatExample.createCriteria();
        criteria.andTrainCodeEqualTo(trainCode);
        return trainSeatMapper.selectByExample(trainSeatExample);
    }
}
