package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.collection.CollUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.date.DateUtil;
import cn.hutool.core.util.ObjectUtil;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.business.domain.DailyTrain;
import com.wei.xin12306.business.domain.DailyTrainExample;
import com.wei.xin12306.business.domain.Train;
import com.wei.xin12306.business.mapper.DailyTrainMapper;
import com.wei.xin12306.business.req.DailyTrainQueryReq;
import com.wei.xin12306.business.req.DailyTrainSaveReq;
import com.wei.xin12306.business.resp.DailyTrainQueryResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.SnowUtil;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Date;
import java.util.HashSet;
import java.util.List;

@Service
public class DailyTrainService {

    private static final Logger LOG = LoggerFactory.getLogger(DailyTrainService.class);

    @Resource
    private DailyTrainMapper dailyTrainMapper;

    @Resource
    private TrainService trainService;

    @Resource
    private DailyTrainStationService dailyTrainStationService;

    @Resource
    private DailyTrainCarriageService dailyTrainCarriageService;

    @Resource
    private DailyTrainSeatService dailyTrainSeatService;

    @Resource
    private DailyTrainTicketService dailyTrainTicketService;

    @Resource
    private SkTokenService skTokenService;

    @Resource
    private org.springframework.transaction.support.TransactionTemplate transactionTemplate;

    @Resource
    private org.springframework.jdbc.core.JdbcTemplate jdbc;

    @Resource
    private TrainStationService trainStationService;

    @Resource
    private TrainSeatService trainSeatService;

    @Resource
    private TrainCarriageService trainCarriageService;

    public void save(DailyTrainSaveReq req) {
        DateTime now = DateTime.now();
        DailyTrain dailyTrain = BeanUtil.copyProperties(req, DailyTrain.class);
        AdminRows.save(dailyTrain, now, dailyTrainMapper::insert, dailyTrainMapper::updateByPrimaryKey);
    }

    public PageResp<DailyTrainQueryResp> queryList(DailyTrainQueryReq req) {
        DailyTrainExample dailyTrainExample = new DailyTrainExample();
        dailyTrainExample.setOrderByClause("date desc, code asc");
        DailyTrainExample.Criteria criteria = dailyTrainExample.createCriteria();
        if (ObjectUtil.isNotNull(req.getDate())) {
            criteria.andDateEqualTo(req.getDate());
        }
        if (ObjectUtil.isNotEmpty(req.getCode())) {
            criteria.andCodeEqualTo(req.getCode());
        }

        return PageQuery.mapped(req, DailyTrainQueryResp.class,
                () -> dailyTrainMapper.selectForDisplay(dailyTrainExample));
    }

    public void delete(Long id) {
        dailyTrainMapper.deleteByPrimaryKey(id);
    }

    /**
     * 生成某日所有车次信息，包括车次、车站、车厢、座位
     * @param date
     */
    public void genDaily(Date date) {
        List<Train> trainList = trainService.selectAll();
        if (CollUtil.isEmpty(trainList)) {
            LOG.info("没有车次基础数据，任务结束");
            return;
        }

        if (completeDay(date, trainList)) { return; }
        for (Train train : trainList) {
            // Self-invocation bypasses @Transactional, so open a transaction for each timetable explicitly.
            transactionTemplate.executeWithoutResult(status -> genDailyTrain(date, train));
        }
    }

    private boolean completeDay(Date date, List<Train> trains) {
        // 只把整日齐备视为一次只读判定，不用总数猜测覆盖；缺一趟仍逐趟加锁重查。
        // 锁定读取会等待正在删除或重建的运行提交，随即释放，不跨越进度回调或生成事务。
        return Boolean.TRUE.equals(transactionTemplate.execute(status -> {
            var codes = new HashSet<>(jdbc.queryForList(
                    "SELECT code FROM daily_train WHERE date=? FOR UPDATE", String.class, date));
            return trains.stream().allMatch(train -> codes.contains(train.getCode()));
        }));
    }

    @Transactional
    public boolean genDailyTrain(Date date, Train train) {
        // Serialize generation for this template, then recheck inside the transaction.
        // Existing runs are immutable: a scheduler rerun must never reset seats or invalidate ticket IDs.
        jdbc.queryForObject("SELECT id FROM train WHERE id=? FOR UPDATE", Long.class, train.getId());
        if (Boolean.TRUE.equals(jdbc.queryForObject(
                "SELECT EXISTS(SELECT 1 FROM daily_train WHERE date=? AND code=?)", Boolean.class, date, train.getCode()))) {
            return false;
        }
        // 仅在本趟事务中复用按站序、座位 ID 排好的模板，下一趟仍在取得锁后重新读取。
        var stations = trainStationService.selectByTrainCode(train.getCode());
        TimetableTime.validate(stations);
        trainCarriageService.ensureSimulatedCarriages(train);
        var seats = trainSeatService.selectByTrainCode(train.getCode());
        if (seats.isEmpty()) {
            trainSeatService.genTrainSeat(train.getCode());
            seats = trainSeatService.selectByTrainCode(train.getCode());
            if (seats.isEmpty()) {
                throw new IllegalArgumentException("车厢没有可用座位，请检查席别和排数");
            }
        }
        // Acquire the budget locks before regenerating the associated seat and inventory rows.
        skTokenService.guardRegeneration(date, train.getCode());
        LOG.info("生成日期【{}】车次【{}】的信息开始", DateUtil.formatDate(date), train.getCode());
        // 删除该车次已有的数据
        DailyTrainExample dailyTrainExample = new DailyTrainExample();
        dailyTrainExample.createCriteria()
                .andDateEqualTo(date)
                .andCodeEqualTo(train.getCode());
        dailyTrainMapper.deleteByExample(dailyTrainExample);

        // 生成该车次的数据
        DateTime now = DateTime.now();
        DailyTrain dailyTrain = BeanUtil.copyProperties(train, DailyTrain.class);
        dailyTrain.setId(SnowUtil.getSnowflakeNextId());
        dailyTrain.setCreateTime(now);
        dailyTrain.setUpdateTime(now);
        dailyTrain.setDate(date);
        dailyTrainMapper.insert(dailyTrain);

        // 生成该车次的车站数据
        dailyTrainStationService.genDaily(date, train.getCode(), stations);

        // 生成该车次的车厢数据
        dailyTrainCarriageService.genDaily(date, train.getCode());

        // 生成该车次的座位数据
        var counts = dailyTrainSeatService.genDaily(date, train.getCode(), stations.size(), seats);

        // 生成该车次的余票数据
        dailyTrainTicketService.genDaily(dailyTrain, date, train.getCode(), stations,
                type -> counts.getOrDefault(type.getCode(), 0));

        // 生成令牌余量数据
        skTokenService.genDaily(date, train.getCode(), seats.size(), stations.size());

        LOG.info("生成日期【{}】车次【{}】的信息结束", DateUtil.formatDate(date), train.getCode());
        return true;
    }

    /** Generate previous departures too, so a train boarding today after midnight is searchable. */
    public void ensureWindow(java.time.LocalDate today, int days) {
        if (days < 1 || days > 31) { throw new IllegalArgumentException("生成窗口必须在1至31天之间"); }
        int offset = maxDayOffset();
        for (var day = today.minusDays(offset); day.isBefore(today.plusDays(days)); day = day.plusDays(1)) {
            genDaily(TimetableTime.date(day));
        }
    }

    private int maxDayOffset() {
        Integer offset = jdbc.queryForObject(
                "SELECT COALESCE(MAX(GREATEST(arrival_day_offset,departure_day_offset)),0) FROM train_station", Integer.class);
        if (offset == null || offset < 0 || offset > 14) { throw new IllegalArgumentException("跨天天数超出范围"); }
        return offset;
    }

    /** 日批逐趟提交，重跑只补缺失运行；录入未完成的单个车次不会阻断其他模板。 */
    public GenerationProgress generateWindow(java.time.LocalDate today, int days,
                                            java.util.function.Consumer<GenerationProgress> observer) {
        if (days < 1 || days > 31) { throw new IllegalArgumentException("生成窗口必须在1至31天之间"); }
        int offset = maxDayOffset();
        List<Train> trains = trainService.selectAll();
        int total = (days + offset) * trains.size();
        int completed = 0, created = 0, skipped = 0, failed = 0;
        String lastTrain = null, error = null;
        observer.accept(new GenerationProgress(total, 0, 0, 0, 0, null, null));
        for (var day = today.minusDays(offset); day.isBefore(today.plusDays(days)); day = day.plusDays(1)) {
            Date date = TimetableTime.date(day);
            boolean complete = !trains.isEmpty() && completeDay(date, trains);
            for (Train train : trains) {
                lastTrain = train.getCode();
                try {
                    if (!complete && Boolean.TRUE.equals(transactionTemplate.execute(
                            status -> genDailyTrain(date, train)))) {
                        created++;
                    } else { skipped++; }
                } catch (IllegalArgumentException incomplete) {
                    failed++;
                    error = train.getCode() + " / " + day + ": " + incomplete.getMessage();
                    LOG.warn("日批跳过未就绪车次：{}", error);
                }
                completed++;
                observer.accept(new GenerationProgress(total, completed, created, skipped, failed, lastTrain, error));
            }
        }
        return new GenerationProgress(total, completed, created, skipped, failed, lastTrain, error);
    }

    public record GenerationProgress(int total, int completed, int created, int skipped, int failed,
                                     String lastTrainCode, String errorMessage) { }
}
