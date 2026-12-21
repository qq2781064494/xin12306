package com.wei.xin12306.business.service.journey;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** 无座是独立的本地区间额度，售罄的有座库存不能自动转为站票。 */
@Service
public class JourneyStandingInventoryService {
    private final JdbcTemplate jdbc;
    private final int defaultCapacity;

    public JourneyStandingInventoryService(JdbcTemplate jdbc,
            @Value("${railway.journey.simulated-standing-capacity:12}") int defaultCapacity) {
        if (defaultCapacity < 0 || defaultCapacity > 1000) {
            throw new IllegalArgumentException("模拟无座容量必须在0至1000之间");
        }
        this.jdbc = jdbc;
        this.defaultCapacity = defaultCapacity;
    }

    @Transactional
    public void ensureInventory() {
        // 只初始化缺失配置和区间。重启、刷新与重复生成绝不能重置已使用的额度。
        jdbc.update("""
                INSERT IGNORE INTO train_standing_capacity(train_code,capacity)
                SELECT code,? FROM train
                """, defaultCapacity);
        jdbc.update("""
                INSERT IGNORE INTO daily_train_standing_inventory
                    (`date`,train_code,segment_index,capacity,remaining,update_time)
                SELECT s.`date`,s.train_code,s.`index`,c.capacity,c.capacity,NOW(3)
                FROM daily_train_station s
                JOIN train_standing_capacity c ON c.train_code=s.train_code
                JOIN daily_train_station n ON n.`date`=s.`date` AND n.train_code=s.train_code
                    AND n.`index`=s.`index`+1
                """);
    }
}
