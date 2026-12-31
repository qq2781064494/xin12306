-- 在固定运行图迁移后执行。保留始发日唯一约束，乘车日索引覆盖旧记录的始发日回退。
ALTER TABLE daily_train_ticket
    DROP INDEX ticket_boarding_route,
    ADD INDEX ticket_boarding_route (departure_date, `start`, `end`, `date`),
    ADD INDEX ticket_end (`end`),
    ALGORITHM=INPLACE, LOCK=NONE;
