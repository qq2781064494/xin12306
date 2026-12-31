package com.wei.xin12306.business.service;

import com.wei.xin12306.business.domain.AdminRow;
import com.wei.xin12306.common.util.SnowUtil;
import java.util.Date;
import java.util.function.Consumer;

/** 管理端普通单行写入；唯一性、车厢座数等规则仍由对应服务先处理。 */
final class AdminRows {
    private AdminRows() { }

    static <T extends AdminRow> void save(T row, Date now, Consumer<T> insert, Consumer<T> update) {
        row.setUpdateTime(now);
        if (row.getId() == null) {
            row.setId(SnowUtil.getSnowflakeNextId());
            row.setCreateTime(now);
            insert.accept(row);
        } else {
            // 按主键完整更新，保留请求中的创建时间，不把缺失的 ID 当作可更新记录。
            update.accept(row);
        }
    }
}
