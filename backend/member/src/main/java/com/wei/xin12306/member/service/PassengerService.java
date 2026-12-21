package com.wei.xin12306.member.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import com.github.pagehelper.PageHelper;
import com.github.pagehelper.PageInfo;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.SnowUtil;
import com.wei.xin12306.member.domain.Passenger;
import com.wei.xin12306.member.domain.PassengerExample;
import com.wei.xin12306.member.enums.PassengerTypeEnum;
import com.wei.xin12306.member.mapper.PassengerMapper;
import com.wei.xin12306.member.req.PassengerQueryReq;
import com.wei.xin12306.member.req.PassengerSaveReq;
import com.wei.xin12306.member.resp.PassengerQueryResp;
import jakarta.annotation.Resource;
import org.springframework.stereotype.Service;

import java.util.List;

/** 乘车人服务，所有写操作都以当前登录会员为数据边界。 */
@Service
public class PassengerService {
    @Resource
    private PassengerMapper passengerMapper;

    public void save(PassengerSaveReq req) {
        Long memberId = LoginMemberContext.getId();
        DateTime now = DateTime.now();
        Passenger passenger = BeanUtil.copyProperties(req, Passenger.class);
        if (passenger.getId() == null) {
            passenger.setId(SnowUtil.getSnowflakeNextId());
            passenger.setMemberId(memberId);
            passenger.setCreateTime(now);
            passenger.setUpdateTime(now);
            passengerMapper.insert(passenger);
            return;
        }
        // 更新前必须带上会员条件，防止通过修改 id 越权修改他人乘车人。
        Passenger owned = findOwned(passenger.getId(), memberId);
        passenger.setMemberId(owned.getMemberId());
        passenger.setUpdateTime(now);
        passengerMapper.updateByPrimaryKeySelective(passenger);
    }

    public PageResp<PassengerQueryResp> queryList(PassengerQueryReq req) {
        PassengerExample example = new PassengerExample();
        example.createCriteria().andMemberIdEqualTo(LoginMemberContext.getId());
        example.setOrderByClause("id desc");
        PageHelper.startPage(req.getPage(), req.getSize());
        List<Passenger> passengers = passengerMapper.selectByExample(example);
        PageInfo<Passenger> info = new PageInfo<>(passengers);
        PageResp<PassengerQueryResp> result = new PageResp<>();
        result.setTotal(info.getTotal());
        result.setList(BeanUtil.copyToList(passengers, PassengerQueryResp.class));
        return result;
    }

    public List<PassengerQueryResp> queryMine() {
        PassengerExample example = new PassengerExample();
        example.createCriteria().andMemberIdEqualTo(LoginMemberContext.getId());
        example.setOrderByClause("name asc");
        return BeanUtil.copyToList(passengerMapper.selectByExample(example), PassengerQueryResp.class);
    }

    public void delete(Long id) {
        findOwned(id, LoginMemberContext.getId());
        passengerMapper.deleteByPrimaryKey(id);
    }

    /** 为演示环境创建默认乘车人；实际生产环境应由会员自己维护。 */
    public void init() {
        PassengerSaveReq req = new PassengerSaveReq();
        req.setName("张三");
        req.setIdCard("123456789123456789");
        req.setType(PassengerTypeEnum.ADULT.getCode());
        save(req);
    }

    private Passenger findOwned(Long id, Long memberId) {
        PassengerExample example = new PassengerExample();
        example.createCriteria().andIdEqualTo(id).andMemberIdEqualTo(memberId);
        List<Passenger> list = passengerMapper.selectByExample(example);
        if (list.isEmpty()) {
            throw new IllegalArgumentException("乘车人不存在或不属于当前会员");
        }
        return list.get(0);
    }
}
