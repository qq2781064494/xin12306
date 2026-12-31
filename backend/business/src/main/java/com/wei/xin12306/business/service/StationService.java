package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.exception.BusinessExceptionEnum;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.business.domain.Station;
import com.wei.xin12306.business.domain.StationExample;
import com.wei.xin12306.business.mapper.StationMapper;
import com.wei.xin12306.business.req.StationQueryReq;
import com.wei.xin12306.business.req.StationSaveReq;
import com.wei.xin12306.business.resp.StationQueryResp;
import jakarta.annotation.Resource;
import org.springframework.stereotype.Service;

import java.util.List;

@Service
public class StationService {

    @Resource
    private StationMapper stationMapper;

    public void save(StationSaveReq req) {
        DateTime now = DateTime.now();
        Station station = BeanUtil.copyProperties(req, Station.class);
        if (station.getId() == null) {
            var byName = new StationExample();
            byName.createCriteria().andNameEqualTo(req.getName());
            if (stationMapper.countByExample(byName) > 0) {
                throw new BusinessException(BusinessExceptionEnum.BUSINESS_STATION_NAME_UNIQUE_ERROR);
            }
        }
        AdminRows.save(station, now, stationMapper::insert, stationMapper::updateByPrimaryKey);
    }

    public PageResp<StationQueryResp> queryList(StationQueryReq req) {
        StationExample stationExample = new StationExample();
        stationExample.setOrderByClause("id desc");

        return PageQuery.mapped(req, StationQueryResp.class,
                () -> stationMapper.selectForDisplay(stationExample));
    }

    public void delete(Long id) {
        stationMapper.deleteByPrimaryKey(id);
    }

    public List<StationQueryResp> queryAll() {
        // 下拉框每次读取全部车站，让 MyBatis 直接填入响应对象，避免逐站反射复制。
        return stationMapper.selectAllForDisplay();
    }
}
