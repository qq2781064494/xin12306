package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.collection.CollUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.date.DateUtil;
import cn.hutool.core.util.EnumUtil;
import cn.hutool.core.util.ObjUtil;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.business.domain.DailyTrain;
import com.wei.xin12306.business.domain.DailyTrainTicket;
import com.wei.xin12306.business.domain.DailyTrainTicketExample;
import com.wei.xin12306.business.domain.TrainStation;
import com.wei.xin12306.business.enums.SeatTypeEnum;
import com.wei.xin12306.business.enums.TrainTypeEnum;
import com.wei.xin12306.business.mapper.DailyTrainTicketMapper;
import com.wei.xin12306.business.req.DailyTrainTicketQueryReq;
import com.wei.xin12306.business.req.DailyTrainTicketSaveReq;
import com.wei.xin12306.business.resp.DailyTrainTicketQueryResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.SnowUtil;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.cache.annotation.CachePut;
import org.springframework.cache.annotation.Cacheable;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.Date;
import java.util.List;
import java.util.function.ToIntFunction;

@Service
public class DailyTrainTicketService {

    private static final Logger LOG = LoggerFactory.getLogger(DailyTrainTicketService.class);

    @Resource
    private DailyTrainTicketMapper dailyTrainTicketMapper;

    @Resource
    private TrainStationService trainStationService;

    @Resource
    private DailyTrainSeatService dailyTrainSeatService;

    public void save(DailyTrainTicketSaveReq req) {
        DateTime now = DateTime.now();
        DailyTrainTicket dailyTrainTicket = BeanUtil.copyProperties(req, DailyTrainTicket.class);
        // Older admin clients omit travel dates; retain their original same-day interpretation.
        if (dailyTrainTicket.getDepartureDate() == null) { dailyTrainTicket.setDepartureDate(req.getDate()); }
        if (dailyTrainTicket.getArrivalDate() == null) { dailyTrainTicket.setArrivalDate(req.getDate()); }
        AdminRows.save(dailyTrainTicket, now, dailyTrainTicketMapper::insert, dailyTrainTicketMapper::updateByPrimaryKey);
    }

    @Cacheable(value = "DailyTrainTicketService.queryList3")
    public PageResp<DailyTrainTicketQueryResp> queryList3(DailyTrainTicketQueryReq req) {
        LOG.info("测试缓存击穿");
        return null;
    }

    @CachePut(value = "DailyTrainTicketService.queryList")
    public PageResp<DailyTrainTicketQueryResp> queryList2(DailyTrainTicketQueryReq req) {
        return queryList(req);
    }

    public PageResp<DailyTrainTicketQueryResp> queryList(DailyTrainTicketQueryReq req) {
        return queryList(req, false);
    }

    /** Public search uses boarding date, while administration continues to address original run dates. */
    public PageResp<DailyTrainTicketQueryResp> queryForTravelDate(DailyTrainTicketQueryReq req) {
        return queryList(req, true);
    }

    private PageResp<DailyTrainTicketQueryResp> queryList(DailyTrainTicketQueryReq req, boolean boardingDate) {
        DailyTrainTicketExample dailyTrainTicketExample = new DailyTrainTicketExample();
        // Different original departure dates can board on the same day; sort those trips by boarding time.
        dailyTrainTicketExample.setOrderByClause((boardingDate ? "COALESCE(departure_date, `date`)" : "`date`")
                + " desc, start_time asc, train_code asc, `start_index` asc, `end_index` asc");
        DailyTrainTicketExample.Criteria criteria = dailyTrainTicketExample.createCriteria();
        if (ObjUtil.isNotNull(req.getDate())) {
            if (boardingDate) {
                criteria.andDepartureDateEqualTo(req.getDate());
                // Legacy SQL fixtures can omit the new dates; keep those same-day runs searchable.
                dailyTrainTicketExample.or().andDepartureDateIsNull().andDateEqualTo(req.getDate());
            } else {
                criteria.andDateEqualTo(req.getDate());
            }
        }
        for (var filter : dailyTrainTicketExample.getOredCriteria()) {
            if (ObjUtil.isNotEmpty(req.getTrainCode())) { filter.andTrainCodeEqualTo(req.getTrainCode()); }
            if (ObjUtil.isNotEmpty(req.getStart())) { filter.andStartEqualTo(req.getStart()); }
            if (ObjUtil.isNotEmpty(req.getEnd())) { filter.andEndEqualTo(req.getEnd()); }
        }

        // 宽结果集只排序票号，限定车次或站点时沿用原索引；公众无日期查询仍按实际乘车日排序。
        boolean train = ObjUtil.isNotEmpty(req.getTrainCode());
        if (!train && ObjUtil.isEmpty(req.getStart()) && ObjUtil.isEmpty(req.getEnd())
                && (!boardingDate || req.getDate() != null) && req.getPage() > 0 && req.getSize() > 0) {
            return broadPage(req, criteria.isValid() ? dailyTrainTicketExample : null);
        }
        // 跨日筛选也能利用原始索引；由数据库在同一条语句中枚举日期，不假设固定售票窗口。
        boolean acrossDays = req.getDate() == null && (train || ObjUtil.isNotEmpty(req.getStart()));
        if (acrossDays) {
            return PageQuery.mapped(req, DailyTrainTicketQueryResp.class,
                    () -> dailyTrainTicketMapper.selectAcrossDays(dailyTrainTicketExample, train));
        }
        return PageQuery.select(req, DailyTrainTicketQueryResp.class,
                () -> dailyTrainTicketMapper.selectByExample(dailyTrainTicketExample));
    }

    private PageResp<DailyTrainTicketQueryResp> broadPage(DailyTrainTicketQueryReq req, DailyTrainTicketExample filter) {
        var page = new PageResp<DailyTrainTicketQueryResp>();
        long total = dailyTrainTicketMapper.countByExample(filter);
        int size = req.getSize();
        long offset = (req.getPage() - 1L) * size;
        page.setTotal(total);
        if (offset >= total) {
            page.setList(List.of());
        } else if (filter == null && offset == 0) {
            page.setList(dailyTrainTicketMapper.firstPage(size - 1, size));
        } else {
            // 仅前四分之一的无筛选页值得从日期索引再走一次偏移；阈值只影响执行计划。
            Long last = filter == null && offset + size <= total / 4 ? offset + size - 1 : null;
            page.setList(dailyTrainTicketMapper.pageById(filter, last, offset, size));
        }
        return page;
    }

    public void delete(Long id) {
        dailyTrainTicketMapper.deleteByPrimaryKey(id);
    }

    @Transactional
    public void genDaily(DailyTrain dailyTrain, Date date, String trainCode) {
        genDaily(dailyTrain, date, trainCode, trainStationService.selectByTrainCode(trainCode),
                type -> dailyTrainSeatService.countSeat(date, trainCode, type.getCode()));
    }

    // 单独重建时查询实际容量；整趟事务则复用同一站序及刚写入的分席别容量。
    void genDaily(DailyTrain dailyTrain, Date date, String trainCode, List<TrainStation> stationList,
                  ToIntFunction<SeatTypeEnum> capacity) {
        LOG.info("生成日期【{}】车次【{}】的余票信息开始", DateUtil.formatDate(date), trainCode);

        // 删除某日某车次的余票信息
        DailyTrainTicketExample dailyTrainTicketExample = new DailyTrainTicketExample();
        dailyTrainTicketExample.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode);
        dailyTrainTicketMapper.deleteByExample(dailyTrainTicketExample);

        if (stationList == null || stationList.size() < 2) { return; }

        DateTime now = DateTime.now();
        // 只计算实际会用到的到发日和相邻段里程，首站无到达、末站无发车也能正常生成。
        int size = stationList.size();
        var distances = new BigDecimal[size];
        var arrivals = new Date[size];
        for (int j = 1; j < size; j++) {
            var end = stationList.get(j);
            arrivals[j] = TimetableTime.atDay(date, end.getArrivalDayOffset());
            // 仅缺失里程才用运行分钟模拟计价，排除停站时间，保留显式的零里程。
            distances[j] = end.getKm() != null ? end.getKm()
                    : BigDecimal.valueOf(TimetableTime.runningMinutes(stationList.get(j - 1), end))
                            .multiply(BigDecimal.valueOf(5, 1));
        }

        BigDecimal rate = EnumUtil.getFieldBy(TrainTypeEnum::getPriceRate, TrainTypeEnum::getCode, dailyTrain.getType());
        var ydz = new Fare(SeatTypeEnum.YDZ, capacity, rate);
        var edz = new Fare(SeatTypeEnum.EDZ, capacity, rate);
        var rw = new Fare(SeatTypeEnum.RW, capacity, rate);
        var yw = new Fare(SeatTypeEnum.YW, capacity, rate);
        var yz = new Fare(SeatTypeEnum.YZ, capacity, rate);
        List<DailyTrainTicket> batch = new java.util.ArrayList<>(256);
        for (int i = 0; i < size - 1; i++) {
            var start = stationList.get(i);
            Date departure = TimetableTime.atDay(date, start.getDepartureDayOffset());
            BigDecimal distance = BigDecimal.ZERO;
            for (int j = i + 1; j < size; j++) {
                var end = stationList.get(j);
                distance = distance.add(distances[j]);
                var ticket = new DailyTrainTicket();
                ticket.setId(SnowUtil.getSnowflakeNextId());
                ticket.setDate(date);
                ticket.setDepartureDate(departure);
                ticket.setArrivalDate(arrivals[j]);
                ticket.setTrainCode(trainCode);
                ticket.setStart(start.getName());
                ticket.setStartPinyin(start.getNamePinyin());
                ticket.setStartTime(start.getOutTime());
                ticket.setStartIndex(start.getIndex());
                ticket.setEnd(end.getName());
                ticket.setEndPinyin(end.getNamePinyin());
                ticket.setEndTime(end.getInTime());
                ticket.setEndIndex(end.getIndex());
                ticket.setYdz(ydz.seats());
                ticket.setYdzPrice(ydz.price(distance));
                ticket.setEdz(edz.seats());
                ticket.setEdzPrice(edz.price(distance));
                ticket.setRw(rw.seats());
                ticket.setRwPrice(rw.price(distance));
                ticket.setYw(yw.seats());
                ticket.setYwPrice(yw.price(distance));
                ticket.setYz(yz.seats());
                ticket.setYzPrice(yz.price(distance));
                ticket.setCreateTime(now);
                ticket.setUpdateTime(now);
                batch.add(ticket);
                if (batch.size() == 256) {
                    insertGenerationBatch(batch);
                    batch.clear();
                }
            }
        }
        if (!batch.isEmpty()) { insertGenerationBatch(batch); }
        LOG.info("生成日期【{}】车次【{}】的余票信息结束", DateUtil.formatDate(date), trainCode);

    }

    // 容量和单价只在本趟复用，不跨车缓存；完整区间在最后一次乘法后才舍入到分。
    private record Fare(int seats, BigDecimal unit) {
        Fare(SeatTypeEnum type, ToIntFunction<SeatTypeEnum> capacity, BigDecimal rate) {
            this(Math.max(0, capacity.applyAsInt(type)), type.getPrice().multiply(rate));
        }

        BigDecimal price(BigDecimal distance) {
            return distance.multiply(unit).setScale(2, RoundingMode.HALF_UP);
        }
    }

    private void insertGenerationBatch(List<DailyTrainTicket> batch) {
        // 固定批次上限控制SQL大小；任一批未完整写入时，由外层运行事务一起回滚。
        if (dailyTrainTicketMapper.insertMany(List.copyOf(batch)) != batch.size()) {
            throw new IllegalStateException("每日区间余票批量生成不完整");
        }
    }

    public DailyTrainTicket selectByUnique(Date date, String trainCode, String start, String end) {
        DailyTrainTicketExample dailyTrainTicketExample = new DailyTrainTicketExample();
        dailyTrainTicketExample.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode)
                .andStartEqualTo(start)
                .andEndEqualTo(end);
        List<DailyTrainTicket> list = dailyTrainTicketMapper.selectByExample(dailyTrainTicketExample);
        if (CollUtil.isNotEmpty(list)) {
            return list.get(0);
        } else {
            return null;
        }
    }
}
