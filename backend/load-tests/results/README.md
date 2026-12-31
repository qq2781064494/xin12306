# 历史压测结果

本目录集中保存历史压测批次、汇总报告和原始证据。压测脚本、JMeter 共用模板及服务配置位于 [上一级](../README.md)。

## 报告入口

| 内容 | 报告 |
| --- | --- |
| 新建临时栈，JMeter 同步与持续发压 | [网关分档结果](jmeter-gateway-20261230.md) · [分段时间](order-stages-20261229.md) |
| 100 线程连续抢票，普通入口固定速率复测 | [各批响应、出票与 JTL 校验值](jmeter-ordinary-20261230.md) |
| 占座短批与连接等待 | [间隔对照与 JFR 诊断批次](jmeter-seat-pages-20261230.md) |
| 440,895 条区间票翻页 | [分页时间与响应摘要](ticket-pages-20261230.md) |
| 1,200 座销售图、每日座位第二页 | [20 线程 JMeter 读请求及 H2 对照](jmeter-display-20261230.md) |
| 并发优化过程与各轮测试索引 | [并发购票复盘](concurrency-retrospective-2026-12-08.md) |
| 问题定位、修复和对照记录 | [问题记录](known-issues-2026-12-01.md) |
| 可靠性验收覆盖范围 | [验收矩阵](acceptance-matrix-2026-12-02.md) |
| 六档并发与故障专项验收 | [最终验收报告](result-final-2026-12-02.md) |
| 全链路与末座竞争强化验收 | [严格验收报告](result-strict-2026-12-02.md) |
| 最初的基线与分档测试 | [首轮结果](result-2026-12-01.md)、[分档结果](tiered-result-2026-12-01.md) |

## 批次目录

| 名称 | 记录内容 |
| --- | --- |
| `strict-full-chain-*` | 从购票请求到最终出票与库存对账的全链路测试 |
| `strict-last-seat-*` | 多个请求竞争最后一张票 |
| `reliability-*` | 单次可靠性或分档并发测试 |
| `fault-*` | 消息、服务、事务、重试等故障场景 |
| `final-tiered-*` | 多档测试的汇总清单与各档执行日志 |
| `transport-control-*`、`transport-wire-*` | 网络对照、连接耗时和抓包诊断 |
| `seat-selection-regression/` | 选座单元测试修复前后的结果 |

批次名中的日期是测试车次日期，实际执行时间以 `manifest.json` 中的 `started_at` 为准。历史通过、失败、中断和发压前退出的批次分别保留。

## 文件约定

`manifest.json` 保存参数及结果，`samples.jtl` 保存请求样本，`post-audit.json` 保存独立对账，JFR、CSV 和 TSV 保存性能采样。部分历史文件已压缩为 `.gz`，报告链接使用实际文件名。

原始日志、JSON 清单、JTL 和性能记录保留原有内容，包括当时的绝对路径和哈希。当前查阅路径为 `backend/load-tests/results/<批次名>/`；审计和分析工具也支持直接传入批次名。含登录凭据的 `users.csv` 及其压缩文件继续保留在本地并受 Git 忽略规则保护。

报告中的复现命令默认以 `backend/` 为工作目录，详见 [执行说明](../README.md)。技术参考见 [可靠出票技术依据](../reliability-sources-2026-12-02.md)。
