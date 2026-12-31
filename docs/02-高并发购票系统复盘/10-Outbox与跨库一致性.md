# 第二卷 · 10　Outbox与跨库一致性

## 1. 一个本地事务不能替另一个服务回滚

设 Business 已选出 01A，调用 Member 保存车票。Member 提交成功时网线断开。Business 看到异常，若直接回滚占座，它就会把已经属于甲的 01A 再卖给乙。若先提交占座再临时发一条普通消息，进程又可能正好死在二者之间，留下“永远没人去写票”的预留。

这是两个不同的空隙：**是否记住还有事要做**，以及**工作做过但结果不确定时能否安全重做**。本项目分别用本地持久待办和会员回执处理。

| 备选思路 | 能解决的问题 | 仍需承担的代价 |
| --- | --- | --- |
| 事务内同步 RPC | 调用路径直观 | 持锁等待网络，远端提交不能被本地异常撤销 |
| 本地提交后直接发消息 | 避开事务内 RPC | 提交到发布之间的崩溃窗口 |
| 事务消息 | 可协调消息和生产端本地事务 | 要有本地事务回查，消费端仍要处理重复与外部副作用 |
| 跨资源协调事务 | 参与者都支持对应协议时可协调提交 | 需要相应接入、资源锁定和恢复协议；不能默认普通 HTTP 已参与 |
| 本地 Outbox 加幂等接收 | 业务写与待办在本库共同提交，远端按身份确认 | 多一步扫描和状态，允许短暂不一致，需监控长时间未完成的任务 |

上表是今天根据代码重做的技术选型分析。它不代表每种方案都在仓库中实现或压测过。

## 2. 三次本地提交，外加一次最终确认

```mermaid
sequenceDiagram
    participant B as Business
    participant D as 业务库
    participant M as Member
    participant T as 会员库
    B->>D: T1 受理事件 订单 I 额度
    B->>D: T2 条件占座 区间扣减 W 出票待办
    D-->>B: 事务已提交
    B->>M: 按订单号投递全部票项
    M->>T: T3 订单回执和本单全部票项
    T-->>M: 已提交
    M--xB: 首次确认丢失
    B->>M: 同订单号 同内容再次投递
    M->>T: 核对已有回执及内容
    M-->>B: 已办理
    B->>D: T4 订单 S 待办 SENT
```

- **T1 受理。** `order_acceptance` 有两个职责：唯一请求映射和可重发的车次唤醒事件。它的 `sent_at` 表示唤醒消息已获发送确认，绝不表示已写票。
- **T2 预留。** [AfterConfirmOrderService](../../backend/business/src/main/java/com/wei/xin12306/business/service/AfterConfirmOrderService.java) 将每位乘客对应的实际车厢座位写进交付载荷，连同位图、余票和 W 一起提交。`ticket_outbox.order_id` 唯一。后来加入的批量路径也按每笔订单保存独立载荷。查[两个事件表的区别](../../backend/sql/migrations/20261202-business-reliability.sql)。
- **T3 出票。** [Member TicketService.saveBatch](../../backend/member/src/main/java/com/wei/xin12306/member/service/TicketService.java) 先 `INSERT IGNORE` 争取订单回执。新单已持有唯一键，在同一事务用一次多值插入写 1–5 张票，缺一张就整体回滚。只有未插入新回执才 `FOR UPDATE` 验证原状态与载荷摘要；已关闭或内容不同均拒绝。多订单 `saveOrders` 另有批量检查与主键仲裁。见[新单与重放对照](../模块文档/票务后端/会员出票性能复测.md)。
- **T4 确认。** [TicketOutboxService.completeIssued 与 completeBatch](../../backend/business/src/main/java/com/wei/xin12306/business/service/TicketOutboxService.java) 核对订单状态，写 S 和 `delivery_state=SENT`。T3 成功而 T4 失败时，不能反向取消 T3；未确认的交付仍可按原订单号再次核验。

注意 T2 和 T3 之间还有短暂的领取事务，图中省略以突出业务事实。外部 HTTP 等待不需要始终持有占座锁和连接。W 允许用户暂时看不到票，也允许 Member 已有票但 Business 尚未收到确认。

提交 W 和待办后，开启 `orders.ticket-delivery-commit-wakeup` 会请求一次本机派发。开始扫描时释放排队位，扫描期间的多次提醒可合并为一次补扫。工作线程满载或派发失败，仍保留默认 100 ms 周期检查。[通知时序](../模块文档/票务后端/并发购票与唤醒复测.md)和[投递条件](../../backend/business/src/main/java/com/wei/xin12306/business/service/TicketOutboxService.java)要一起读。

## 3. 为什么“查不到票”仍不足以释放座位

假设查票返回空，十毫秒后旧请求才抵达 Member 并成功。如果按一次空查询释放座位，仍会重复出售。必须让“以后也不能再出票”成为可持久化的事实。

[会员关闭迁移](../../backend/sql/migrations/20261202-member-ticket-closure.sql)给 `ticket_receipt` 增加状态。[closeUnissued](../../backend/member/src/main/java/com/wei/xin12306/member/service/TicketService.java) 与写票共用订单主键：若回执已是 S，则返回已出票；否则尝试留下 C 关闭记录，后到写票必被拒绝。这里 C 属于会员回执，区别于 Business 订单 C 的用户取消。

| 关闭核验结果 | Business 的动作 |
| --- | --- |
| 已成功 S | 确认当前订单已出票，保留库存占用，完成待办 |
| 已关闭 C | 才能执行本地库存补偿 |
| 不可达、响应不完整或状态未知 | 维持预留，记录错误，等待后续核验 |

[TicketCompensationService.compensate](../../backend/business/src/main/java/com/wei/xin12306/business/service/TicketCompensationService.java) 只处理等待出票的订单，锁定车次座位、仅清除本单对应区段，再根据所有座位当前位图重建各区间各席别余票，写 F、退原份额并把待办标为 `COMPENSATED`。整车重算开销较重，适合作为异常恢复；它保留相邻订单后来占用的区间，避免直接还原旧位图抹掉别人。

重建时，[`rebuild`](../../backend/business/src/main/java/com/wei/xin12306/business/service/TicketCompensationService.java) 从右向左找每个起点后的首个占用位置 `next`。当 `next ≥ to`，该座可卖 `[from,to)`。按起点、席别累计后缀和，按锁定顺序每批最多写 256 个已有站对。[补偿复测](../模块文档/票务后端/出票路径性能复测.md)覆盖相邻段和整单回滚。

## 4. 实验与自测

[第二乘客写入失败](../../backend/load-tests/results/fault-2027-01-06-batch-rollback-fd8359/evidence.json)验证一单中途失败时没有半张订单；[应答丢失](../../backend/load-tests/results/fault-2027-02-05-response-loss-19317a/evidence.json)则验证重试前 Member 已经提交一票一回执，实际出现读超时，最终仍只有原票。两者都可能表现为 RPC 抛异常，处理重点完全相反。

**练习：** 把图中的崩溃点分别放在 T2 前、T2 后、T3 后、T4 后。预期稳定恢复依据依次为 I、W 和待办、会员已成功回执、Business 终态。要先根据提交边界判断事实，不能仅凭异常类型分类。

**自测：为什么补偿不把整座恢复成购买前的图？** 本单预留期间另一单可能合法占用了相邻区间。恢复整图会抹掉后者，必须只清本单的段，并基于新的整体现状计算余票。

[本卷目录](README.md) · [上一章：RocketMQ异步受理](09-RocketMQ异步受理.md) · [下一章：幂等与故障恢复](11-幂等与故障恢复.md)
