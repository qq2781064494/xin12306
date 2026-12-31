package com.wei.xin12306.${module}.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.util.ObjectUtil;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.PageQuery;
import com.wei.xin12306.common.util.SnowUtil;
import com.wei.xin12306.${module}.domain.${Domain};
import com.wei.xin12306.${module}.domain.${Domain}Example;
import com.wei.xin12306.${module}.mapper.${Domain}Mapper;
import com.wei.xin12306.${module}.req.${Domain}QueryReq;
import com.wei.xin12306.${module}.req.${Domain}SaveReq;
import com.wei.xin12306.${module}.resp.${Domain}QueryResp;
import jakarta.annotation.Resource;
import org.springframework.stereotype.Service;

@Service
public class ${Domain}Service {

    @Resource
    private ${Domain}Mapper ${domain}Mapper;

    public void save(${Domain}SaveReq req) {
        DateTime now = DateTime.now();
        ${Domain} ${domain} = BeanUtil.copyProperties(req, ${Domain}.class);
        if (ObjectUtil.isNull(${domain}.getId())) {
            ${domain}.setId(SnowUtil.getSnowflakeNextId());
            ${domain}.setCreateTime(now);
            ${domain}.setUpdateTime(now);
            ${domain}Mapper.insert(${domain});
        } else {
            ${domain}.setUpdateTime(now);
            ${domain}Mapper.updateByPrimaryKey(${domain});
        }
    }

    public PageResp<${Domain}QueryResp> queryList(${Domain}QueryReq req) {
        ${Domain}Example ${domain}Example = new ${Domain}Example();
        ${domain}Example.setOrderByClause("id desc");
        return PageQuery.select(req, ${Domain}QueryResp.class,
                () -> ${domain}Mapper.selectByExample(${domain}Example));
    }

    public void delete(Long id) {
        ${domain}Mapper.deleteByPrimaryKey(id);
    }
}
