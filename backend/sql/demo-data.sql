-- 本地验收演示数据：只写入一个独立车次 G1001，不会删除已有业务数据。
-- 如果车次编码已经存在，INSERT IGNORE 会跳过对应记录，避免重复执行时报唯一键错误。
SET NAMES utf8mb4;
USE train12306_business;

INSERT IGNORE INTO station (id, name, name_pinyin, name_py, create_time, update_time) VALUES
  (910000000000000001, '北京', 'beijing', 'BJ', NOW(3), NOW(3)),
  (910000000000000002, '天津', 'tianjin', 'TJ', NOW(3), NOW(3)),
  (910000000000000003, '上海', 'shanghai', 'SH', NOW(3), NOW(3));

INSERT IGNORE INTO train (id, code, type, start, start_pinyin, start_time, end, end_pinyin, end_time, create_time, update_time) VALUES
  (910000000000000101, 'G1001', 'G', '北京', 'beijing', '08:00:00', '上海', 'shanghai', '12:00:00', NOW(3), NOW(3));

INSERT IGNORE INTO train_station (id, train_code, `index`, name, name_pinyin, in_time, out_time, stop_time, km, create_time, update_time) VALUES
  (910000000000000201, 'G1001', 1, '北京', 'beijing', NULL, '08:00:00', '00:02:00', 0.00, NOW(3), NOW(3)),
  (910000000000000202, 'G1001', 2, '天津', 'tianjin', '09:00:00', '09:02:00', '00:02:00', 120.00, NOW(3), NOW(3)),
  (910000000000000203, 'G1001', 3, '上海', 'shanghai', '12:00:00', NULL, '00:00:00', 840.00, NOW(3), NOW(3));

-- 一节二等座车厢，2 排 × 5 列，座位由 TrainSeatService 按 SeatColEnum 自动生成。
INSERT IGNORE INTO train_carriage (id, train_code, `index`, seat_type, seat_count, row_count, col_count, create_time, update_time) VALUES
  (910000000000000301, 'G1001', 1, '2', 10, 2, 5, NOW(3), NOW(3));
