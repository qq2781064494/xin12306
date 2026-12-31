package com.wei.xin12306.common.util;

import cn.hutool.core.bean.BeanUtil;
import com.github.pagehelper.PageHelper;
import com.github.pagehelper.PageInfo;
import com.wei.xin12306.common.req.PageReq;
import com.wei.xin12306.common.resp.PageResp;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.List;
import java.util.function.Supplier;

/** 过滤和排序留在业务层；回调只执行本次需要分页的 Mapper 查询。 */
public final class PageQuery {
    private static final Logger LOG = LoggerFactory.getLogger(PageQuery.class);

    private PageQuery() { }

    public static <T> PageResp<T> select(PageReq req, Class<T> type, Supplier<? extends List<?>> query) {
        return selectRows(req, type, query, rows -> BeanUtil.copyToList(rows, type));
    }

    /** Mapper 已直接映射响应时，保留当前页对象，不做同类型的反射复制。 */
    public static <T> PageResp<T> mapped(PageReq req, Class<T> type, Supplier<List<T>> query) {
        return selectRows(req, type, query, rows -> rows);
    }

    private static <T, R extends List<?>> PageResp<T> selectRows(PageReq req, Class<T> type,
            Supplier<R> query, java.util.function.Function<R, List<T>> project) {
        R rows;
        // Page.close 会清除线程分页状态，即使回调在 MyBatis 拦截器执行前抛错。
        try (var ignored = PageHelper.startPage(req.getPage(), req.getSize())) {
            rows = query.get();
        }
        // DTO 拷贝只保留当前页，必须从原始查询结果取完整条数。
        var info = new PageInfo<>(rows);
        LOG.info("{} 查询页码：{}，每页条数：{}，总行数：{}，总页数：{}",
                type.getSimpleName(), req.getPage(), req.getSize(), info.getTotal(), info.getPages());
        var page = new PageResp<T>();
        page.setTotal(info.getTotal());
        page.setList(project.apply(rows));
        return page;
    }
}
