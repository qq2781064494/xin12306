"""输出隔离查票基准所需的 SQL，不打开数据库或读取本机服务配置。"""

import sys
from pathlib import Path

# 复用项目自带的来源校验、车站和车次导入逻辑，仅增加基准专用的 15 天模拟余票。
backend = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend / "scripts"))
from railway_data import import_sql, load_snapshot

snapshot = load_snapshot(backend / "data/railway/snapshot.json")
print(import_sql(snapshot))
for day in range(15):
    # 同一天最多 500 个运行、29,393 条区间。主键只在这个空的测试库内有意义。
    print(f"""
    SET @run_id = {day * 1000}, @ticket_id = {day * 50000};
    SET @run_day = DATE_ADD(CURDATE(), INTERVAL {day} DAY);
    INSERT INTO daily_train (id, `date`, code, type, `start`, start_pinyin, start_time,
                            `end`, end_pinyin, end_time, create_time, update_time)
    SELECT (@run_id := @run_id + 1), @run_day, code, type, `start`, start_pinyin, start_time,
           `end`, end_pinyin, end_time, create_time, update_time FROM train;
    INSERT INTO daily_train_ticket
      (id, `date`, train_code, `start`, start_pinyin, start_time, start_index, `end`, end_pinyin,
       end_time, end_index, departure_date, arrival_date, ydz, ydz_price, edz, edz_price, rw,
       rw_price, yw, yw_price, yz, yz_price, create_time, update_time)
    SELECT (@ticket_id := @ticket_id + 1), d.`date`, d.code,
           s.name, s.name_pinyin, s.out_time, s.`index`, e.name, e.name_pinyin, e.in_time, e.`index`,
           DATE_ADD(d.`date`, INTERVAL s.departure_day_offset DAY),
           DATE_ADD(d.`date`, INTERVAL e.arrival_day_offset DAY),
           16, 125, 40, 89, 0, 0, 0, 0, 0, 0, NOW(3), NOW(3)
    FROM daily_train d JOIN train_station s ON s.train_code = d.code
    JOIN train_station e ON e.train_code = d.code AND s.`index` < e.`index`
    WHERE d.`date` = @run_day;
    """)
print("ANALYZE TABLE daily_train_ticket;")
