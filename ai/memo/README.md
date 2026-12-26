# memo 记忆模块

从 `references/memo/` 迁入，保留 L0 事件、L1 记忆、L2 场景、L3 画像、来源下钻和后台加工，供未来 Agent 使用。

## 配置和依赖

与知识库共用根目录 `requirements.txt`、`config/python-constraints.txt`、`config/python.lock`。复用同一个 MySQL、Redis、Nacos、Milvus 和可选 Neo4j；默认使用 MySQL 的 `memo` 库和共享 Redis 逻辑库 8。

配置来自 Nacos `SHARED`、`MEMO`；异步数据库 URL 与 Alembic URL 从同一连接派生。正常入口不再读取本目录 `.env` 或个人 opencode 文件。旧 `.env` 只留作本机迁移备份，不提交。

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

当前仍为可信本机入口。Nacos 配置权限不替代记忆数据权限；接入多人 Agent 前须绑定认证主体和 user_id，隔离/外置进程内 turn 上下文。目录迁移不自动执行 Alembic 迁移、清空数据库、重建向量或提取记忆。

## 测试

```bash
cd ai/memo
../../.venv/bin/python -m pytest -q
```

单测显式注入 `config/fixtures/memo.yaml`，不读取真实账号或个人配置。真实协议测试需要本机 socket 权限。`demo/` 保留为可选观察工具，使用同一配置；原设计说明在 [UPSTREAM_README.md](UPSTREAM_README.md)，实际配置与启动以本页及根目录配置说明为准。
