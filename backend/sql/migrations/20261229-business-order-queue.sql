-- 在 20261207-business-background-indexes 之后执行。保留恢复扫描按车次取首个 id 的索引前缀。
ALTER TABLE confirm_order
    DROP INDEX order_runnable,
    ADD INDEX order_runnable (`status`, `date`, train_code, id, create_time),
    ALGORITHM=INPLACE, LOCK=NONE;
