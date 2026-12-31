# 多人协同出行 Agent

[接入 GPRSI 使用反馈](../../docs/模块文档/同行Agent/同行Agent接入GPRSI.md)：按草稿字段记录实际采纳、纠正与改意愿，自动评测明确预算错误的修复候选。默认关闭，演示和正式业务来源分开。

[设计方案](../../docs/模块文档/同行Agent/多人协同出行多Agent技术实现方案.md)的独立 Python 应用。API 接受本人操作，Worker 在离线时继续处理等待、协商和复核。两者只访问 Agent 自有库。用户端在 [同行计划](../../frontend/web/src/views/main/trips.vue)。

最终实现、18项门槛审计及剩余语义失败见[交付报告](../../docs/模块文档/同行Agent/多人出行最终交付报告.md)。[319道主任务题库](benchmark/README.md)及20道冻结补充题分开评测模型原答、Harness校验和长期恢复；[结果索引](results/README.md)区分真实模型、同答回放及实际项目服务。

当前本机v21可访问[会员一](http://127.0.0.1:18025/demo/1)、[会员二](http://127.0.0.1:18025/demo/2)，真实Luna medium、模拟身份与票务。下文为重新启动的通用命令，已有会话运行时请用空闲端口；演示退出会清理自己的临时任务库。

## 本机演示

使用根目录 Python 3.11 虚拟环境和前端 workspace。缺依赖时先按[配置入口](../../config/README.md)安装。两个命令分别在对应目录执行：

```bash
# frontend/web
npm run build-web-prod

# ai/agents
../../.venv/bin/python -m travel demo --port 18010

# 真实私人模型 + 模拟票务，使用本机已登录的 Codex CLI
../../.venv/bin/python -m travel demo --provider codex --model gpt-6-luna --port 18011
```

两条演示命令任选其一。真实模型演示使用 [会员一](http://127.0.0.1:18011/demo/1) 和 [会员二](http://127.0.0.1:18011/demo/2)。可在“修改私人委托”里输入自然语言，提取后审核再保存。预置场景需要等待真实模型完成多轮请求。正式部署通过 [Nacos 配置](../../config/README.md) 为 API 和 Worker 同时选择 codex，默认 off。演示请使用合成输入。

分别在两个标签页打开 [小林](http://127.0.0.1:18010/demo/1) 和 [小陈](http://127.0.0.1:18010/demo/2)。第三个标签页可用 [会员 3](http://127.0.0.1:18010/demo/3) 接受邀请码。演示使用临时 SQLite、随机演示身份和固定二等座样本，进程退出即清空。只有此入口模拟网关和票务，页面、API、领域逻辑和 Worker 均复用正式实现。

1. 预置上海虹桥 v1：G1、G1225，11:24 和 11:09 抵达。小林提议 G7 后，小陈的私人 Agent 从已获准候选中找出 G1584，两个新到站时间为 13:37 和 14:00。分别确认 v2，等待复核或刷新。只确认一次时 v1 仍然生效。
2. 新建目的站为诸暨的计划，两人用南京南、杭州东作出发站。旧安排选择 G7477、G1377；再分别提议 G1661、G1301。允许单改，拒绝相差 82 分钟的联改。
3. 陪同场景可新建上海虹桥计划，使用北京南、杭州东、嘉兴南。杭州东成员设置独等 15 分钟、有人陪同 30 分钟，提议 G7572。嘉兴南成员答复或撤回，观察待办及旧版失效。固定票项、迟到出票与响应丢失由隔离回放注入。

## 接入项目

1. 按[同行配置](../../config/README.md#同行-agent)补齐私有 bundle、Nacos 权限和独立库。MySQL 5.7 库名默认 `xin12306_agent`，字符集使用 `utf8mb4`；迁移时需要在本库建表的权限。票务端按[接入说明](../../docs/模块文档/票务MCP/12306票务MCP接入与测试.md)准备。
2. 在 `backend/` 执行 `sh mvnw -pl gateway,ticketing-mcp -am package` 并按原流程启动或重启网关、会员及票务服务。网关新增 `/agent-api/**` 和 `POST /ticketing-auth/delegations`。
3. 在 `ai/agents/` 执行 `../../.venv/bin/python -m travel migrate`，使用 Worker 的独立配置运行 Alembic 增量迁移。正式入口启动时不会自动建库或清空数据。
4. 仓库根目录执行 `.venv/bin/python tools/devctl start --services ticketing-mcp,agent,agent-worker`。已运行的服务从参数中去掉。两个 Python 进程也可在本目录分别用 `python -m travel api` 和 `python -m travel worker` 启动。使用原用户端登录后访问 `/trips`。

网关校验会员登录后签发 `X-Agent-Assertion`（HS256，受众 `xin12306-agent`，最长 60 秒）。原始会员 JWT 不进 Agent。用户端明确授权后仅请求 `rail:read`，Agent 通过票务授权桥核对本人、有效期和权限，按旅行加密保存短期委托。既有票务委托最长一小时，跨日任务需本人续权；过期后保留任务和上次观测，不切换管理员凭据。暂停会清除本地授权并撤回相关承诺。

## 模块与限制

| 路径 | 实际行为 |
| --- | --- |
| [api.py](travel/api.py)、[commands.py](travel/commands.py)、[views.py](travel/views.py) | 所有写操作带 `X-Operation-Id`。同主体同号重放原结果，异内容冲突。一次性邀请、2 至 5 人、子集返程、修订检查、本人签字、承诺、成员状态、事件游标。只向收件人投影本人待办。 |
| [personal.py](travel/personal.py)、[negotiation.py](travel/negotiation.py) | 个人 LangGraph 负责查票和初筛，独立模型回合提出建议与反提。支持直达和一次同站中转，保留运行日与上车日。正式求解覆盖已查的全部合法候选，按窗口和排名下界剪枝，每轮最多扩展 16,384 个分支、完整检查 1,024 组，截断须说明。模型和界面的展示上限不截断求解域。反提和条件请求不计作签名。 |
| [providers.py](travel/providers.py)、[advisor.py](travel/advisor.py)、[interpret.py](travel/interpret.py) | 统一 ModelProvider 当前只实现 Codex CLI。私人草稿逐字段填写类型化槽位，区分明确值、待澄清、他人、群体和未涉及；0/false 是有效值，群体条件不分摊成本人授权。本人条件、可见时刻、候选和承诺决定后续校验；无法用布尔值表达的条件性中转交本人。模型超时不重发购票，保留规则求解和结构化表单。 |
| [replanning.py](travel/replanning.py) | 按议题维护依赖、候选和不可变条款，先冻结受影响的动作，再查相关人员。默认同议题条款变更需全员重签。确认后逐段重查原车次、时间、席别与价格，再核对修订切换版本。 |
| [storage.py](travel/storage.py)、[worker.py](travel/worker.py) | 事务内保存旅行聚合、操作收据、工作、事件和站内收件记录。工作按稳定键合并，数据库时钟、租约代次和输入修订阻止迟到覆盖。[本机提示](travel/wakeup.py)只在事务提交、连接归还后发出。四个执行槽共用一个空闲领取循环；没有提示时按 `agent.poll-seconds / 4` 继续查库。工具调用在事务外；查询失败按 5、30、120、900 秒退避。承诺默认 30 分钟、待签最多 1 小时。 |
| [mcp_clients.py](travel/mcp_clients.py)、[references.py](travel/references.py) | 同一成员同一未购段的原车复核只初始化一次会话，两次工具调用均校验并计入预算；跨成员和写操作另建会话。查询窗口、原段报价及组合容量均以票务 MCP 为准。个人资料需显式提供本人凭据和目标会话或文档空间；勾选模型使用后才发送必要片段。 |
| [booking.py](travel/booking.py)、[booking_client.py](travel/booking_client.py) | 独立委托、逐段意图、受控提交、按操作号恢复、单独取消。与 SQLite [执行回放](travel/execution.py) 分开，共用准入与固定事实处理。 |
| [budget.py](travel/budget.py)、[tool_plan.py](travel/tool_plan.py) | 每次唤醒共享调用、时间和上下文预算；保留最近 64 条摘要。只有存在多个获准选择时才由模型选择工具顺序。 |

默认仍为仅规划，演示入口不加载正式执行器。启用项见[配置说明](../../config/README.md)。项目票务写入需要业务库迁移、两端独立桥接凭据及开关；模型和 Agent 不接收验证码。行程确认不占座，逐段购买不是全组原子交易。没有权威终态时保留待核，不凭同车次猜测关联外部订单。正式核对在关闭新购开关后仍可运行。

## 验证

在 `ai/agents/` 执行 `../../.venv/bin/python -m unittest discover -s tests -v`。测试自建临时库、可控时钟及 MCP 替身，不依赖 Nacos 或真实购票端点。

- [联合协商与增量修复](tests/test_negotiation.py)：A/B 四格组合、循环承诺、撤回顺序、部分返程隔离、固定首程、跨夜及合计余票。
- [端到端任务回放](tests/test_application.py)：真实 HTTP 应用、迁移和 Worker，25 天模拟、并发签字、授权交换与过期、响应迟到、重启抢占、超时与新唤醒。
- [同行规划与复核性能复测](../../docs/模块文档/同行Agent/同行规划与复核性能复测.md)：同机 API 提交后通过私有命名管道通知 Worker，异机或通知不可用时仍从自有库按期领取。另见[同行页回查](../../docs/模块文档/同行Agent/同行页面刷新复测.md)。
- [MCP 契约](tests/test_mcp_clients.py)：三套服务目录、入参和响应校验、错误降级、禁止串用凭据。
- [模拟票务一致性](tests/test_execution.py)：原操作号核对、队列和普通受理、抢占与换码、旧方案迟到出票、取消约束。测试的是 Agent 在模拟回执下的行为，不等于真实 Java 购票联调。
- [25 天独立进程回放](../../docs/模块文档/同行Agent/同行25天独立进程回放.md)：临时 SQLite 或 MySQL、独立 HTTP API、双 Worker，窗口等待、陪同撤回、重签、断网、真实进程崩溃及返程完成。模型关闭，时间和票务为模拟，结果含首次失败记录。

确定无合法候选时，私人视图显示 RULE“规则判断”，不调用模型。模型实际建议与程序待办分列；新委托的字段覆盖标记、动态候选输出范围及严格测评来源见[实验报告](../../docs/模块文档/同行Agent/同行模型评测与失败归因.md)。
