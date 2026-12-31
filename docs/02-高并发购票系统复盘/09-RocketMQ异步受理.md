# 第二卷 · 09　RocketMQ异步受理

## 1. 为什么已经用了 MQ，后来还要再引入一个主题

早期普通入口在返回订单号前仍需校验乘客、执行受理事务。把占座和写票挪到后台后，突发流量还是会在这些步骤等待。历史接入采样里，116 个样点有 104 个看到 200 条 Tomcat 工作线程满载。若只增加 HTTP 线程，等待可能转移到连接池。

12 月 7 日引入独立请求主题，把“请尝试购买”先写进 Broker，后台再给出接受或拒绝回执。对照[历史汇总](../../backend/load-tests/results/concurrency-retrospective-2026-12-08.md)和[原始批次](../../backend/load-tests/results/strict-full-chain-2028-05-10-5ad323/manifest.json)，同日 2,000 笔突发的同步受理入口为 155.73 请求/秒、HTTP P99 12.674 秒；排队入口为 365.30 请求/秒、5.361 秒。此时实际落库 146.35 笔/秒，出票只有 7.27 张/秒。两个入口返回的业务进度不同，不能说买到票的速度也提升了两倍。

## 2. 画清两道边界

```mermaid
flowchart TD
    A[排队 HTTP] --> R[请求主题 XIN_ORDER_REQUESTS]
    R --> B[批量受理消费者]
    B -->|拒绝| X[仅记录拒绝回执等结果]
    B -->|接受| D[I 订单和持久受理事件]
    O[普通 HTTP 受理事务] --> D
    D --> E[定时发送车次唤醒]
    E --> M[唤醒主题 CONFIRM_ORDER]
    M --> W[调度占座线程]
    D -->|提交成功后可选本机通知| W
    D -->|数据库定期扫描兜底| W
```

图中主题名是代码缺省值，实际运行可以配置。两个消费者的“已成功处理”含义截然不同：

| 比较点 | 购票请求主题 | 车次唤醒主题 |
| --- | --- | --- |
| 到达前是否一定有 I 订单 | 否 | 唤醒针对已提交的受理记录；执行时可能已被其他线程处理 |
| 消息主要内容 | 请求 ID、会员、购票指令及可选操作号 | 日期、车次等定位信息 |
| 消费者做什么 | 核验并持久化受理或拒绝结果 | 提醒调度器按车次重查可运行工作 |
| 可以只靠扫描 I 订单恢复吗 | 不可以，未落库指令需要 Broker 保留和投递 | 可以兜住已落库未占座的工作，不保证所有外部依赖永远可用 |

### 第一个 ACK：生产端得到 Broker 确认

[QueuedAdmissionService.publish](../../backend/business/src/main/java/com/wei/xin12306/business/service/QueuedAdmissionService.java) 先限制未完成发送数，缺省上限 2,048，避免 HTTP 调用者离开后后台无限积累。Redis 把验证码身份与业务内容绑定，发送前清空验证码及令牌。`asyncSendOrderly` 按首选额度分片映射路由键，目的是减少跨队列分片冲突，不能推导整条链路严格 FIFO。

发送回调只有 `SEND_OK` 才作为新消息成功，非确认返回 `503 UNCONFIRMED`。`DeferredResult` 的 5 秒等待、发送的 3 秒超时、客户端接收响应是不同事件。历史[隔离 Broker 配置](../../backend/load-tests/linux-broker-queued.conf)使用 `SYNC_FLUSH`，这是单 Broker 的磁盘确认，不表示所有生产环境都配了同步刷盘或多副本容灾。

断线后原样重试时，先看 [admission-gate.lua](../../backend/business/src/main/resources/redis/admission-gate.lua) 返回的绑定状态，再看 `publish` 是否查到持久回执。在原绑定仍有效、请求内容相同的前提下：

| 绑定状态 | 已查到本人的接受或拒绝回执 | 尚无可查回执 |
| --- | --- | --- |
| 普通排队绑定，返回码 2 | 返回 202，不再发送 | 可按原 `requestId` 再发消息 |
| 已取得预置名额的 `permit:` 绑定，返回码 5 | 返回 202，不再发送 | 返回 503，避免在发送状态不明时再次投递 |
| 已缓存发送确认的 `sent:` 绑定，返回码 7 | 直接返回 202，不查回执 | 同样直接返回 202 |

所以，避免重复受理不能依赖“消息从不重发”。消费端仍要按同一请求身份核对回执。即使重试得到 202，也要继续查 `requestId` 才知道这笔申请是接受还是拒绝。

### 第二个 ACK：消费端完成受理

[QueuedAdmissionConsumer.prepareStart](../../backend/business/src/main/java/com/wei/xin12306/business/mq/QueuedAdmissionConsumer.java) 注册原生批回调。`consume` 解码消息，交给 [QueuedAdmissionBatchService.accept](../../backend/business/src/main/java/com/wei/xin12306/business/service/QueuedAdmissionBatchService.java)。所有结果持久化且没有畸形项才报告消费成功。若某项消息畸形，合法项仍会尝试处理，但批次请求稍后再消费；已落库项依靠回执去重。要监控异常消息积压，不能指望一直重试修好格式。

### 车次唤醒与扫描

[OrderRecoveryService.recover](../../backend/business/src/main/java/com/wei/xin12306/business/service/OrderRecoveryService.java) 缺省每 3 秒一轮，最多取 4,000 条未标记发送的受理记录，按日期和车次聚合。一次成功发出唤醒后，才把该组的 `sent_at` 标上。消息只提示“这趟车有事”，不要求一个订单一条消息。

[ConfirmOrderConsumer](../../backend/business/src/main/java/com/wei/xin12306/business/mq/ConfirmOrderConsumer.java) 把车次交给调度器。普通受理、队列单笔和批量受理也可在提交后直接通知本机；这一步不写 `sent_at`，不替代请求主题。`scanRunnableOrders` 缺省每 250 ms 查询一次，最多取 50 个待处理车次。三路通知都要重新读取已提交的订单。[本机唤醒和回退](../模块文档/票务后端/网关购票与出票联调.md#启用和回退)解释了为什么可以重复通知。

## 3. 两次看似“消息丢了”的实验

- 首次请求主题冒烟的 20 笔被新消费组从队尾跳过。当前代码为新组选择 `CONSUME_FROM_FIRST_OFFSET`，已有消费进度仍优先。检查[偏移恢复批次](../../backend/load-tests/results/strict-full-chain-2028-05-09-e1bf50/manifest.json)。新组能从仍保留的最早消息消费，不能恢复早已从 Broker 清理的消息。
- [Broker 停机专项](../../backend/load-tests/results/fault-2027-01-03-mq-recovery-f639c4/evidence.json)中，普通入口已提交，受理事件保持未发送，数据库扫描仍可推进，Broker 恢复后事件补发。这次测试早于独立请求主题，不能拿来证明新排队入口在 Broker 停机时仍能接单。

**练习：** 在图上分别擦掉请求消息、车次唤醒、HTTP 应答。预期第一种必须核查 Broker 投递及回执；第二种可由扫描弥补；第三种保留原身份核单。三个事件都可能表现为用户“看不到结果”，排查起点不同。

**自测：一条唤醒对应 100 个订单，消费者只处理 64 个就退出，剩余订单会怎样？** 未完成的 I 仍在库里，可由本轮下一页或后续扫描发现。若每次都查不到，检查 `order_retry.next_attempt`、调度线程及车次锁，不能只查 MQ 堆积。

[本卷目录](README.md) · [上一章：准入预算与令牌演进](08-准入预算与令牌演进.md) · [下一章：Outbox与跨库一致性](10-Outbox与跨库一致性.md)
