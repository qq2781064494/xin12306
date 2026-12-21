-- 本地中转验收的虚构普速车次，不是官方运行图；与已有 G/D 冻结数据分开维护。
-- 不删除任何车次，不修改已生成运行实例。导入后调用每日车次生成接口即可。
SET NAMES utf8mb4;

INSERT IGNORE INTO train
  (id,code,type,`start`,start_pinyin,start_time,`end`,end_pinyin,end_time,create_time,update_time)
VALUES
  (930000000000000101,'K90001','K','北京','beijing','08:00:00','天津','tianjin','10:00:00',NOW(3),NOW(3)),
  (930000000000000102,'K90002','K','天津','tianjin','11:00:00','上海','shanghai','20:00:00',NOW(3),NOW(3)),
  (930000000000000103,'K90003','K','北京','beijing','09:00:00','上海','shanghai','22:00:00',NOW(3),NOW(3));

INSERT IGNORE INTO train_station
  (id,train_code,`index`,name,name_pinyin,in_time,out_time,stop_time,km,arrival_day_offset,departure_day_offset,create_time,update_time)
VALUES
  (930000000000000201,'K90001',1,'北京','beijing',NULL,'08:00:00','00:00:00',0,0,0,NOW(3),NOW(3)),
  (930000000000000202,'K90001',2,'天津','tianjin','10:00:00',NULL,'00:00:00',120,0,0,NOW(3),NOW(3)),
  (930000000000000203,'K90002',1,'天津','tianjin',NULL,'11:00:00','00:00:00',0,0,0,NOW(3),NOW(3)),
  (930000000000000204,'K90002',2,'上海','shanghai','20:00:00',NULL,'00:00:00',1000,0,0,NOW(3),NOW(3)),
  (930000000000000205,'K90003',1,'北京','beijing',NULL,'09:00:00','00:00:00',0,0,0,NOW(3),NOW(3)),
  (930000000000000206,'K90003',2,'上海','shanghai','22:00:00',NULL,'00:00:00',1120,0,0,NOW(3),NOW(3));

-- 每趟车2排5列的模拟硬座；站票额度与物理座位分开。
INSERT IGNORE INTO train_carriage
  (id,train_code,`index`,seat_type,seat_count,row_count,col_count,create_time,update_time)
VALUES
  (930000000000000301,'K90001',1,'5',10,2,5,NOW(3),NOW(3)),
  (930000000000000302,'K90002',1,'5',10,2,5,NOW(3),NOW(3)),
  (930000000000000303,'K90003',1,'5',10,2,5,NOW(3),NOW(3));

INSERT IGNORE INTO train_standing_capacity(train_code,capacity)
VALUES ('K90001',12),('K90002',12),('K90003',12);
