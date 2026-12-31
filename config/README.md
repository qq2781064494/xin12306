# 统一配置入口

Java、知识库、memo、同行 Agent 和前端使用相同的 Nacos 约定。地址唯一来源是 `SHARED/infrastructure.yaml`；各应用读取自己组的 runtime/credentials，敏感共享配置单独授权。

## 安装与引导

根目录使用独立 Python 3.11 环境，不继承个人 Conda 包：

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -r config/python.lock -e shared/python-config -e ai/memo
```

前端在 `frontend/` 执行 `npm ci`，使用一个 workspace 和锁文件。Java 依赖由 `backend/pom.xml` 统一管理，四个服务使用 Hikari，MySQL 驱动与生成器插件引用同一版本属性。

首次维护参考 `bootstrap.env.example` 创建被忽略的 `.env.bootstrap.local`。应用优先使用 `config/local/bootstrap-服务名.env` 的只读账号；发布工具使用 `bootstrap-config-admin.env` 的项目发布账号。新机器需要维护者提供对应引导身份，不提交真实文件。

现有 Nacos 已通过 `tools/nacos-auth.py` 备份并启用鉴权。该工具只适用于原来为空、未鉴权的本机实例；正常环境不要重复执行。它不创建另一个 Nacos。

## 一次迁移与发布

```bash
.venv/bin/python tools/configctl migrate
.venv/bin/python tools/configctl validate
.venv/bin/python tools/configctl publish
.venv/bin/python tools/configctl status --service knowledge
```

`migrate` 显式导入旧本机设置，生成 0600 的 `config/local/bundle.json` 和校验快照；正常服务没有旧文件回退。未鉴权的 Nacos 会拒绝发布。发布保留整组回滚副本并有界回读；失败恢复本项目旧配置，成功后仍须重启应用。

日常参数在 Nacos 维护，不要反复 migrate 覆盖维护者的修改；重新整组发布前核对 bundle 与实际配置。真实 bundle 和回滚副本不能提交。

## 启动

```bash
.venv/bin/python tools/middlewarectl status
.venv/bin/python tools/devctl config
.venv/bin/python tools/devctl check --services ticketing,knowledge,memo,frontend
.venv/bin/python tools/devctl start --services ticketing,knowledge,memo,frontend
.venv/bin/python tools/devctl status
.venv/bin/python tools/devctl stop
```

记忆 worker 通过 `--services memo-worker` 单独启动，避免维护时自动补跑历史提取任务。启动器只管理自己记录且命令身份匹配的进程，端口冲突时不终止其他应用。

`check`、`start` 最多并行读取四个服务的配置；同一服务的配置组仍按清单顺序读取。前端复用网关的公开投影，不继承服务凭据。全部配置和端口检查完成后才按分组顺序启动。`status` 和 `stop` 读取 `runtime/devctl/processes.json`，不重新登录 Nacos。`status/stop --services memo` 同时覆盖受管的 `memo-worker`，但 `start --services memo` 不会启动 Worker。

票务 MCP 通过 `--services ticketing-mcp` 单独启停，默认监听 `127.0.0.1:8005/mcp`。已有私有配置使用 `configctl add-ticketing-mcp` 增量加入新组，不需要重新 migrate；新服务需要单独的 Nacos 读取身份。配置和授权步骤见 [MCP 接入与测试](../docs/模块文档/票务MCP/12306票务MCP接入与测试.md)。

本机知识库当前端口为 **8013**：8011 被其他桌面应用占用，未结束那个应用。管理端通过网关代理 `/kb-api`，MCP 检查客户端也从 Nacos 读取地址。前端挂载前只读取 `/app-config.json` 的公开字段；代理配置不包含 Nacos 凭据。

## 性能相关配置

以下是仓库模板或代码缺省值，已有私有配置不会随检出自动更新。先核对相应组，按现有发布流程更新并重启使用该项的进程。

| 配置位置 | 作用与回退 |
|---|---|
| [BUSINESS/runtime.yaml](nacos/BUSINESS/runtime.yaml) | `orders.seat-commit-wakeup`、`orders.ticket-delivery-commit-wakeup` 模板均为 true；未配置时均为 false。关闭本机提示后保留 MQ、持久待办及周期恢复。见[通知边界](../docs/模块文档/票务后端/网关购票与出票联调.md#启用和回退) |
| BUSINESS | `orders.ordinary-db-reserve` 模板为 2，0 关闭；`orders.seat-coalesce-ms` 为 0，范围 0–20。分别控制普通受理借连接前的等待和短批之间的间隔，详见[并发取舍](../docs/模块文档/配置与记忆/全项目性能与精简验收.md#jmeter-并发与回退项) |
| [KNOWLEDGE/runtime.yaml](nacos/KNOWLEDGE/runtime.yaml) | `kb.sources` 指定源及范围。扫描器 v3 首次同步自动重建代码索引；不会修改旧发布。见[同步契约](../docs/模块文档/知识库/源码同步与快照复测.md) |
| [MEMO/runtime.yaml](nacos/MEMO/runtime.yaml) | 可选 `memo.settings.EMBEDDING_BATCH_SIZE` 默认 1，范围 1–128。不支持数组输入时用 1。见[批响应约束](../docs/模块文档/配置与记忆/Memo向量化与分块复测.md) |

配置变更不会替代 SQL 升级。已有业务库核对[查票](../backend/sql/migrations/20261229-business-ticket-search.sql)和[排队](../backend/sql/migrations/20261229-business-order-queue.sql)索引，按[现有库操作](../docs/模块文档/票务后端/固定运行图接入说明.md#本机初始化)先备份再迁移。

## 同行 Agent

已有私有 bundle 在仓库根目录执行 `.venv/bin/python tools/configctl add-agent`，再执行 `.venv/bin/python tools/configctl validate`。该命令仅更新本地私有 bundle 和校验快照，顺带补齐缺失的票务 MCP 配置。重复执行会保留已有密钥和自定义路由。首次迁移已包含此步骤。

| 服务 | Nacos 只读组 | 私有引导文件（相对 `config/local/`） |
| --- | --- | --- |
| `agent` | `SHARED`、`AGENT`、`AGENT-IDENTITY` | `bootstrap-agent.env` |
| `agent-worker` | `SHARED`、`AGENT` | `bootstrap-agent-worker.env` |
| `gateway` | 原有组另加 `AGENT-IDENTITY` | `bootstrap-gateway.env` |

两个 Agent 进程分别使用专用账号，缺少账号时不会回落到根目录的引导文件。已启用鉴权的 Nacos 需要维护者为新增服务和分组配置上述权限，并将两个新组加入发布账号权限。Gateway 和 API 共享独立的断言签名密钥；Worker 只读取任务库凭据和委托加密密钥。后者用于解密已保存的票务委托，轮换前需处理已有委托。

在现有 MySQL 创建独立逻辑库和账号（默认均为 `xin12306_agent`），密码与私有 `AGENT/credentials.yaml` 中的 `agent.database.password` 一致，权限仅授予此库。按 [Agent 说明](../ai/agents/README.md) 准备任务表。核对私有配置后按上文流程发布，重新构建并重启 Gateway。日常启停分别使用：

```bash
.venv/bin/python tools/devctl check --services agent,agent-worker
.venv/bin/python tools/devctl start --services agent,agent-worker
.venv/bin/python tools/devctl status --services agent,agent-worker
.venv/bin/python tools/devctl stop --services agent,agent-worker
```

Gateway 保留 `/agent-api/**` 前缀转到 `127.0.0.1:8010`。校验会员后只转发最长 60 秒的 `X-Agent-Assertion`，有效期不超过当前登录。另一个入口 `POST /ticketing-auth/delegations` 将本人会员令牌转给票务 MCP 的 `/auth/delegations`，用于换取受限委托。票务工具地址是 `agent.ticketing-url`，默认 `http://127.0.0.1:8005/mcp`。Memo 和 KB 的地址默认留空，待各自身份绑定就绪后再启用。

### 同行模型

API 与 Worker 共用 `AGENT/runtime.yaml`。旧配置和默认模板采用 `agent.model.provider: 'off'`（YAML 中须加引号），继续按规则运行。已有 bundle 再执行一次 `configctl add-agent` 可补齐模型字段，保留已选模型、路由和密钥。启用 Codex CLI 时修改以下三项：

```yaml
agent.model.provider: codex
agent.model.name: ''
agent.model.timeout-seconds: 60
```

模型名称留空使用 CLI 默认值，单次调用超时可设为 1 至 600 秒。两个进程均需在运行账号的 PATH 中找到 `codex`，并使用该账号已有的 CLI 登录态。Nacos 不保存模型登录凭据，也不提供自定义命令行入口。`devctl check --services agent,agent-worker` 只检查配置、端口和命令是否存在，不调用模型。发布后同时重启两个进程。独立演示和评测入口见 [Agent 说明](../ai/agents/README.md)。

### 可选业务入口

正式部署开启购票前先完成[稳定意图迁移及业务检查](../docs/模块文档/票务MCP/同行购票意图与原单核验.md)。增量命令 `tools/configctl add-agent` 在私有 bundle 内给 Business 和票务 MCP 配置一份独立桥接密钥，原有两份非空密钥冲突时拒绝更新。Agent 不持有该密钥。只在项目隔离服务上按以下顺序启用：

1. `BUSINESS/runtime.yaml` 的 `orders.booking-intents.enabled`，与 `BUSINESS/credentials.yaml` 的 `orders.booking-intents.bridge-key`。
2. `TICKETING-MCP/runtime.yaml` 的 `ticketing.mcp.booking-enabled`，与 `TICKETING-MCP/credentials.yaml` 的 `ticketing.mcp.booking-bridge-key`。
3. `AGENT/runtime.yaml` 的 `agent.booking-enabled` 和 `agent.planning-enabled`。先验证核单入口，再开放新增购买。回退时先关新写入口，保留原密钥与 Worker 核对能力，直到未决交易清零。

可选个人资料入口 `agent.memo-url` 使用[会员独立只读服务](../ai/memo/README.md)的 `http://127.0.0.1:8014/mcp`，不得指向内部 8012。文档入口 `agent.kb-url` 使用[KB MCP](../ai/knowledge-base/README.md)的 `http://127.0.0.1:8013/mcp/`。两者默认留空。仅本人授权的会话或空间可查，一次性凭据不存入任务库。

评测使用与业务进程分开的配置。三个评测入口均显式选择 `gpt-6-luna` 和 `medium`。CLI 默认模型和用户的私有登录配置不需要修改。

## 生效和边界

配置拒绝重复键、循环/缺失引用、错误类型、未知 KB 字段和非法预算。请求读取内存中的不可变快照，多跳检索不逐跳访问 Nacos；Python 首次启动不能暗中读取个人目录或 SDK 磁盘缓存。

**本次交付统一为重启生效，未交付自动热更新或完整跨服务发布事务。** 文档、记忆、分类、授权、Token、任务及发布状态保留在原数据存储。旧 `.env`/JSON 作为本机备份保留；生产入口已切到 Nacos，临时测试可显式注入 fixture。

中间件见 [infra/README.md](../infra/README.md)，过程与验证见 [实施记录](../docs/模块文档/配置与记忆/统一配置与记忆模块重构.md#实施与验证)。
