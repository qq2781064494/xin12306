# memo 记忆模块

从 `references/memo/` 迁入，保留 L0 事件、L1 记忆、L2 场景、L3 画像、来源下钻和后台加工。同行 Agent 使用独立的会员会话只读入口。

## 配置和依赖

与知识库共用根目录 `requirements.txt`、`config/python-constraints.txt`、`config/python.lock`。复用同一个 MySQL、Redis、Nacos、Milvus 和可选 Neo4j；默认使用 MySQL 的 `memo` 库和共享 Redis 逻辑库 8。

配置来自 Nacos `SHARED`、`MEMO`；异步数据库 URL 与 Alembic URL 从同一连接派生。正常入口不再读取本目录 `.env` 或个人 opencode 文件。旧 `.env` 只留作本机迁移备份，不提交。

向量化在同一批内复用 HTTP 连接。可选配置 `MEMO/runtime.yaml` 下的 `memo.settings.EMBEDDING_BATCH_SIZE` 默认为 1，兼容只收字符串的服务。仅在后端支持数组输入和逐条返回从 0 开始的 `index` 时调大（上限 128）；按模型输入限制选值，更新后重启使用该配置的进程。详见[分块与向量化复测](../../docs/模块文档/配置与记忆/Memo向量化与分块复测.md)。

从仓库根目录执行：

```bash
.venv/bin/python tools/configctl status --service memo
.venv/bin/python tools/devctl start --services memo
```

MCP 地址由 Nacos 配置，当前为 `http://127.0.0.1:8012/mcp`。worker 会执行原有历史任务恢复，确认模型和数据配置后单独启动：

```bash
.venv/bin/python tools/devctl start --services memo-worker
```

## 接口与边界

保留七个 MCP 工具：`memo_before_turn`、`memo_after_turn`、`memo_memory_search`、`memo_conversation_search`、`memo_drill_down_memory`、`memo_memory_conflicts`、`memo_graph_lineage`。后两项来自现有图投影实现。

内部七项工具的参数、运行环境和会员端差异见 [MCP 使用手册](<memo MCP 使用手册.md>)。向量接口报错、关键词库首次升级或需核验回表时，先看[排障路径](OPERATIONS_RUNBOOK.md#检索与向量化排障)。

上述七个工具属于受信内部入口，单轮上下文保存在内部进程中，不向同行 Agent 开放。Nacos 配置权限不替代记忆数据权限。目录迁移不自动执行 Alembic 迁移、清空数据库、重建向量或提取记忆。

LIKE 和 MySQL FULLTEXT 的候选读取按层选择必要字段，复用同一会话已命中的原文候选，摘要不足时单独补查。无需追加迁移，详见[联合候选与全文召回复测](../../docs/模块文档/配置与记忆/Memo联合候选与全文召回复测.md)。

本地 SQLite 关键词索引会在连接时补齐文档 ID 和有效文档长度索引，旧副本无需重新向量化。大库首次打开要为建索引留出时间和磁盘空间。读优化适用于 `external_bm25`，不改变默认关键词查询或下方的私人查询。详见[关键词索引与更新复测](../../docs/模块文档/配置与记忆/Memo关键词索引与更新复测.md)。

## 同行 Agent 私人查询

[独立只读服务](app/adapters/member_mcp.py)默认仅监听 `127.0.0.1:8014/mcp`，与原 `8012/mcp` 分进程、分工具注册表。使用现有 Memo Nacos 配置、数据库和 Redis；不在原进程上挂新路由。在 `ai/memo/` 启动：

```bash
../../.venv/bin/python -m app.adapters.member_mcp serve --port 8014
```

由受信 Memo 维护者核实会员身份、该会员在 Memo 的同号 `user_id`、私人 `session_id` 的归属和本人授权后，从另一个终端签发。当前不根据昵称或同名账号自动关联。以下为参数示例，须替换成已核实的用户及会话，输出目录应为本人有权访问的私有目录：

```bash
../../.venv/bin/python -m app.adapters.member_mcp issue \
  --user-id 101 --session-id trip-a --ttl-seconds 600 \
  --output ../../config/local/memo-grant-101.json
```

命令只新建权限为 `0600` 的文件，内容为 `grantId`、`accessToken`、`expiresAt`（Unix 秒），标准输出只打印撤销用的授权 ID。令牌默认十分钟有效，最长一小时；Redis 只以令牌摘要为键，绑定会员、会话、到期时间。保管令牌的受信连接器通过 `Authorization: Bearer memo_...` 请求服务，不能把令牌放进提示词、工具参数或共享行程。提前撤销用：

```bash
../../.venv/bin/python -m app.adapters.member_mcp revoke --grant-id '签发时返回的授权ID'
```

只读服务只注册 `memo_memory_search`，接收 `user_id`、`session_id`、`query`、`limit`（1 至 5）。每次 HTTP 请求重新查授权，查询结束时再次检查过期或撤销状态。与授权不符的用户和会话一律拒绝。复用 `MemoOpsService.memory_search` 的 SQL 关键词查询，严格限定同一会员、明确会话、`active` 状态的 L1 记忆；不会读取无会话全局记忆，不调用外部 embedding，不返回原对话、附件或来源引用。该入口没有注册和撤销委托的 HTTP API。

## 测试

```bash
cd ai/memo
../../.venv/bin/python -m pytest -q
```

单测显式注入 `config/fixtures/memo.yaml`，不读取真实账号或个人配置。真实协议测试需要本机 socket 权限。`demo/` 保留为可选观察工具，使用同一配置；原设计说明在 [UPSTREAM_README.md](UPSTREAM_README.md)，实际配置与启动以本页及根目录配置说明为准。

在 `ai/memo/` 执行 `../../.venv/bin/python -m pytest -q tests/test_member_mcp.py tests/test_mcp_server.py tests/test_memo_tools.py` 可验证两个工具目录及查询边界。[互通测试](tests/test_member_mcp.py)用 Agent 实际的 `MemoClient` 连接临时 HTTP 端口，执行真实的 FastMCP 协议、查询服务与 SQL，使用合成记录、临时 SQLite 和 Redis 授权存储替身，不需要用户账户或正在运行的 Memo 服务。
