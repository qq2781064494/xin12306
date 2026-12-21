-- 增量升级：保留既有订单、座位位图和余票，不执行任何清表或库存重置。
ALTER TABLE daily_train_ticket
    ADD COLUMN yz INT NOT NULL DEFAULT 0 COMMENT '硬座余票',
    ADD COLUMN yz_price DECIMAL(8,2) NOT NULL DEFAULT 0 COMMENT '本地模拟硬座票价';

-- 无座额度由本地配置决定；0 表示该车次不提供无座，不表示无限容量。
CREATE TABLE IF NOT EXISTS train_standing_capacity (
    train_code VARCHAR(20) NOT NULL,
    capacity INT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (train_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='本地模拟车次无座容量';

CREATE TABLE IF NOT EXISTS daily_train_standing_inventory (
    `date` DATE NOT NULL COMMENT '列车始发日',
    train_code VARCHAR(20) NOT NULL,
    segment_index INT NOT NULL COMMENT '区间起点站序，终点为下一站',
    capacity INT UNSIGNED NOT NULL,
    remaining INT UNSIGNED NOT NULL,
    update_time DATETIME(3) NOT NULL,
    PRIMARY KEY (`date`,train_code,segment_index),
    CONSTRAINT journey_standing_remaining CHECK (remaining<=capacity)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='本地模拟每日无座区间余量';
