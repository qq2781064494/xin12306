# CSA 中转查询

入口为用户端 `/ticket` 的“中转方案”页签；保留原有“单程余票”页签。
后端实现位于 `business/service/journey/`，使用容量约束的时间范围 CSA，
按总耗时返回推荐方案，不枚举所有可能路径，也不是严格的 K 最短路径算法。

## 数据库升级

已有项目只执行增量脚本，不能重新执行会清表的 `sql/business.sql`：

```sh
mysql --default-character-set=utf8mb4 train12306_business \
  < sql/migrations/20261221-business-csa-journey.sql
```

此脚本增加硬座余票与价格、车次无座容量配置和每日区间无座库存。
跨天字段需要先应用项目已有的 `20261221-business-fixed-timetable.sql`。
增量 ALTER 只执行一次；无座库存初始化使用 INSERT IGNORE，重启不会重置余量。

可选的 `sql/journey-demo-data.sql` 增加 K90001、K90002、K90003 三个**虚构本地普速车次**，
用于“北京→天津→上海”验收；不将其混入官方冻结快照。
导入后重启 Business，已有固定运行图任务会补齐每日车次。
真实普速模板可用 `scripts/railway_data.py --codes ...` 收集；导入支持 G/D/C/K/T/Z 和纯数字车次。
运行图采集范围不等于全国覆盖，票价、编组、余票和无座容量均为本地模拟。

## 接口

`GET /business/journey/query`，沿用网关登录 token 和 CommonResp 包装。

| 参数 | 含义 |
| --- | --- |
| date | 首程实际上车日，yyyy-MM-dd |
| start / end | 车站名；首版只支持同站换乘 |
| trainCategory | ALL / HIGH_SPEED（G、D、C）/ CONVENTIONAL |
| seatPolicy | SEATED_ONLY（含卧铺）/ ALLOW_STANDING / STANDING_ONLY |
| passengers | 1 至 5，默认 1；每程单个可选席别须满足人数 |
| limit | 1 至 50，默认 20，控制推荐集合展示数量 |

结果包含 items、hasMore、searchEnd、inventoryUpdatedAt 和 elapsedMillis。
每个方案包含总耗时、单人票价、换乘次数和 legs；每程返回原始 ticketId、
runDate、实际到发日期、时刻、等待时间、所选席别和符合条件的可售席别。
票号使用字符串，避免 JavaScript 丢失 bigint 精度。
“有座/卧铺”允许每程选择不同席别；“仅无座”要求每程都有足够站票额度。
人数不保证相邻座位；金额为每人金额。

## 算法和库存

- `JourneyRepository` 批量读取完整区间余票与无座区间数据。
- `TimetableIndexService` 在后台每两秒生成不可变快照，一次性发布。
- `JourneyModel.Snapshot` 将相邻停靠站连接按出发时间排序，并预先分为三组车种数组。
- `CsaJourneyPlanner` 反向扫描连接，维护站点时间剖面与车内候选。
  车内状态保留下车站序，使用完整上下车区间判断可售性，避免拼接不同座位。
  站点剖面保留两个不同首程运行实例，用于排除同车重新上车造成的伪换乘。
  搜索排除返回出发站的绕路，避免把离站再返回等待下一班车当作推荐。
- 扫描循环不访问数据库/Redis；行程链表共享后续路径，减少复制。
- `JourneyQueryService` 对展示候选批量复核库存；发现售罄时刷新并补搜一次。
  结果仍为查询瞬时信息，最终座位预留由现有订单事务决定。

默认首程限定所选日期；后续连接可跨天，截止边界为该日零点后 72 小时。
不固定限制换乘次数，实际范围受已生成的可售运行实例和搜索窗口限制。
运行实例按“始发日+车次”标识，上车日与始发日不可互换。
同站默认预留 20 分钟，为本地业务配置，不代表各站官方最短换乘时间。

无座余量取完整乘车区间各相邻段余量的最小值，缺失段按不可售处理。
`train_standing_capacity` 为每车次配置容量，0 表示不提供无座；
初始化只填缺失行，修改已有运行实例余量需单独维护。
当前无座功能提供查询；有座/卧铺/硬座可逐程进入既有预订流程，
不提供无座出票或多程原子联合出票。硬座已接入既有座位位图及区间库存扣减。

## 配置和验证

`railway.journey.transfer-minutes=20`、`window-days=3`、
`refresh-millis=2000`、`simulated-standing-capacity=12`。
无座默认额度设为 0 可关闭后续未配置车次的默认站票。
快照加载失败不会发布半成品，超过 15 秒仍未恢复时查询拒绝返回过期索引。

```sh
# Maven 工作目录为 backend/
sh mvnw -pl business -am test -DfailIfNoTests=false
python3 scripts/journey_smoke.py --base http://127.0.0.1:8008 --iterations 80
# 可选：消耗1张独立虚构 K90001 车次的模拟硬座，核对完整出票链路。
python3 scripts/journey_smoke.py --book-hard-seat --iterations 80

# 前端工作目录为 frontend/web/
npm run test:journey
npm run build-web-prod
```

算法测试覆盖 120 组随机小图与独立完整区间图穷举比对、完整区间座位连续性、
同车续乘、车种/席位过滤、人数、跨天、超过两次换乘及售罄后补搜。
另有 50000 连接的内存扫描基准；完整 HTTP 验收报告位于
`backend/log/railway-local/journey-smoke-result.json`，不能将内存扫描耗时冒充接口响应耗时。

全工程扩大测试时，既有 `member/src/test/java/WeiTest.java` 位于默认包且未指定
Spring Boot 启动类，出现配置定位异常；中转业务模块测试可独立运行。
