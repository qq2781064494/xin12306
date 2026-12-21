package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.collection.CollUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.date.DateUtil;
import cn.hutool.core.util.EnumUtil;
import cn.hutool.core.util.ObjUtil;
import cn.hutool.core.util.ObjectUtil;
import com.github.pagehelper.PageHelper;
import com.github.pagehelper.PageInfo;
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
        if (ObjectUtil.isNull(dailyTrainTicket.getId())) {
            dailyTrainTicket.setId(SnowUtil.getSnowflakeNextId());
            dailyTrainTicket.setCreateTime(now);
            dailyTrainTicket.setUpdateTime(now);
            dailyTrainTicketMapper.insert(dailyTrainTicket);
        } else {
            dailyTrainTicket.setUpdateTime(now);
            dailyTrainTicketMapper.updateByPrimaryKey(dailyTrainTicket);
        }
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

    // @Cacheable(value = "DailyTrainTicketService.queryList")
    public PageResp<DailyTrainTicketQueryResp> queryList(DailyTrainTicketQueryReq req) {
        return queryList(req, false);
    }

    /** Public search uses boarding date, while administration continues to address original run dates. */
    public PageResp<DailyTrainTicketQueryResp> queryForTravelDate(DailyTrainTicketQueryReq req) {
        return queryList(req, true);
    }

    private PageResp<DailyTrainTicketQueryResp> queryList(DailyTrainTicketQueryReq req, boolean boardingDate) {
        // 常见的缓存过期策略
        // TTL 超时时间
        // LRU 最近最少使用
        // LFU 最近最不经常使用
        // FIFO 先进先出
        // Random 随机淘汰策略
        // 去缓存里取数据，因数据库本身就没数据而造成缓存穿透
        // if (有数据) { null []
        //     return
        // } else {
        //     去数据库取数据
        // }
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

        LOG.info("查询页码：{}", req.getPage());
        LOG.info("每页条数：{}", req.getSize());
        PageHelper.startPage(req.getPage(), req.getSize());
        List<DailyTrainTicket> dailyTrainTicketList = dailyTrainTicketMapper.selectByExample(dailyTrainTicketExample);

        PageInfo<DailyTrainTicket> pageInfo = new PageInfo<>(dailyTrainTicketList);
        LOG.info("总行数：{}", pageInfo.getTotal());
        LOG.info("总页数：{}", pageInfo.getPages());

        List<DailyTrainTicketQueryResp> list = BeanUtil.copyToList(dailyTrainTicketList, DailyTrainTicketQueryResp.class);

        PageResp<DailyTrainTicketQueryResp> pageResp = new PageResp<>();
        pageResp.setTotal(pageInfo.getTotal());
        pageResp.setList(list);
        return pageResp;
    }

    public void delete(Long id) {
        dailyTrainTicketMapper.deleteByPrimaryKey(id);
    }

    @Transactional
    public void genDaily(DailyTrain dailyTrain, Date date, String trainCode) {
        LOG.info("生成日期【{}】车次【{}】的余票信息开始", DateUtil.formatDate(date), trainCode);

        // 删除某日某车次的余票信息
        DailyTrainTicketExample dailyTrainTicketExample = new DailyTrainTicketExample();
        dailyTrainTicketExample.createCriteria()
                .andDateEqualTo(date)
                .andTrainCodeEqualTo(trainCode);
        dailyTrainTicketMapper.deleteByExample(dailyTrainTicketExample);

        // 查出某车次的所有的车站信息
        List<TrainStation> stationList = trainStationService.selectByTrainCode(trainCode);
        if (CollUtil.isEmpty(stationList)) {
            LOG.info("该车次没有车站基础数据，生成该车次的余票信息结束");
            return;
        }

        DateTime now = DateTime.now();
        // 同一次运行的席别容量和计价系数不随区间变化，只查一次，避免站数平方级重复查询。
        int ydz = dailyTrainSeatService.countSeat(date, trainCode, SeatTypeEnum.YDZ.getCode());
        int edz = dailyTrainSeatService.countSeat(date, trainCode, SeatTypeEnum.EDZ.getCode());
        int rw = dailyTrainSeatService.countSeat(date, trainCode, SeatTypeEnum.RW.getCode());
        int yw = dailyTrainSeatService.countSeat(date, trainCode, SeatTypeEnum.YW.getCode());
        int yz = dailyTrainSeatService.countSeat(date, trainCode, SeatTypeEnum.YZ.getCode());
        BigDecimal priceRate = EnumUtil.getFieldBy(TrainTypeEnum::getPriceRate, TrainTypeEnum::getCode, dailyTrain.getType());
        List<DailyTrainTicket> batch = new java.util.ArrayList<>(256);
        for (int i = 0; i < stationList.size(); i++) {
            // 得到出发站
            TrainStation trainStationStart = stationList.get(i);
            BigDecimal sumKM = BigDecimal.ZERO;
            for (int j = (i + 1); j < stationList.size(); j++) {
                TrainStation trainStationEnd = stationList.get(j);
                // Missing official mileage stays NULL in the source. Use elapsed minutes only
                // as a documented simulated fare basis, never as imported real-world distance.
                BigDecimal fareDistance = trainStationEnd.getKm();
                if (fareDistance == null) {
                    fareDistance = BigDecimal.valueOf(TimetableTime.runningMinutes(stationList.get(j - 1), trainStationEnd))
                            .multiply(new BigDecimal("0.5"));
                }
                sumKM = sumKM.add(fareDistance);

                DailyTrainTicket dailyTrainTicket = new DailyTrainTicket();
                dailyTrainTicket.setId(SnowUtil.getSnowflakeNextId());
                dailyTrainTicket.setDate(date);
                dailyTrainTicket.setDepartureDate(TimetableTime.atDay(date, trainStationStart.getDepartureDayOffset()));
                dailyTrainTicket.setArrivalDate(TimetableTime.atDay(date, trainStationEnd.getArrivalDayOffset()));
                dailyTrainTicket.setTrainCode(trainCode);
                dailyTrainTicket.setStart(trainStationStart.getName());
                dailyTrainTicket.setStartPinyin(trainStationStart.getNamePinyin());
                dailyTrainTicket.setStartTime(trainStationStart.getOutTime());
                dailyTrainTicket.setStartIndex(trainStationStart.getIndex());
                dailyTrainTicket.setEnd(trainStationEnd.getName());
                dailyTrainTicket.setEndPinyin(trainStationEnd.getNamePinyin());
                dailyTrainTicket.setEndTime(trainStationEnd.getInTime());
                dailyTrainTicket.setEndIndex(trainStationEnd.getIndex());
                // 票价 = 里程之和 * 座位单价 * 车次类型系数
                BigDecimal ydzPrice = sumKM.multiply(SeatTypeEnum.YDZ.getPrice()).multiply(priceRate).setScale(2, RoundingMode.HALF_UP);
                BigDecimal edzPrice = sumKM.multiply(SeatTypeEnum.EDZ.getPrice()).multiply(priceRate).setScale(2, RoundingMode.HALF_UP);
                BigDecimal rwPrice = sumKM.multiply(SeatTypeEnum.RW.getPrice()).multiply(priceRate).setScale(2, RoundingMode.HALF_UP);
                BigDecimal ywPrice = sumKM.multiply(SeatTypeEnum.YW.getPrice()).multiply(priceRate).setScale(2, RoundingMode.HALF_UP);
                // No carriage of a type means zero available seats, never a negative inventory sentinel.
                dailyTrainTicket.setYdz(Math.max(0, ydz));
                dailyTrainTicket.setYdzPrice(ydzPrice);
                dailyTrainTicket.setEdz(Math.max(0, edz));
                dailyTrainTicket.setEdzPrice(edzPrice);
                dailyTrainTicket.setRw(Math.max(0, rw));
                dailyTrainTicket.setRwPrice(rwPrice);
                dailyTrainTicket.setYw(Math.max(0, yw));
                dailyTrainTicket.setYwPrice(ywPrice);
                // 硬座沿用既有的座位位图与完整区间库存，普速预订不另建一套扣减流程。
                dailyTrainTicket.setYz(Math.max(0, yz));
                dailyTrainTicket.setYzPrice(sumKM.multiply(SeatTypeEnum.YZ.getPrice()).multiply(priceRate)
                        .setScale(2, RoundingMode.HALF_UP));
                dailyTrainTicket.setCreateTime(now);
                dailyTrainTicket.setUpdateTime(now);
                batch.add(dailyTrainTicket);
                if (batch.size() == 256) {
                    insertGenerationBatch(batch);
                    batch.clear();
                }
            }
        }
        if (!batch.isEmpty()) { insertGenerationBatch(batch); }
        LOG.info("生成日期【{}】车次【{}】的余票信息结束", DateUtil.formatDate(date), trainCode);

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
