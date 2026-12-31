# memo 运维排障手册

下文命令从 `ai/memo/` 运行，先在仓库根按[配置入口](../../config/README.md)安装锁定依赖并激活根目录 `.venv`。检查配置摘要和迁移状态可先用 `config`、`migrations`；`check` 会访问服务。`worker` 会恢复任务，带 `--execute` 的重试和回滚需另行核实目标。

## 基础检查

```bash
python -m app.ops.cli check
python -m app.ops.cli config
python -m app.ops.cli migrations
python -m app.ops.cli retrieval-status
python -m app.ops.cli host-contract
```

## 检索与向量化排障

| 现象 | 要先核实的路径 | 处理 |
|---|---|---|
| 私人查询找不到记忆 | 会员端 8014 是否持有对应用户和会话的授权、目标 L1 是否 active | 只查授权会话的 SQL 关键词；不要切到内部 8012 或重建 Milvus 来绕过范围 |
| 摘要候选比预期少 | `retrieval-status` 确认关键词后端，再分开看原文与摘要 | LIKE 和 FULLTEXT 在同一会话复用事件候选；摘要不足可能补查。检查[候选和回表](../../docs/模块文档/配置与记忆/Memo联合候选与全文召回复测.md) |
| 首次打开关键词库慢 | 是否启用了 `external_bm25`，是否在旧 SQLite 副本补索引 | 核对磁盘空间和[索引更新代价](../../docs/模块文档/配置与记忆/Memo关键词索引与更新复测.md)，无需重做向量 |
| 向量接口拒收数组或返回乱序 | 服务是否支持批量输入、每条 index、同一模型和维度 | 兼容值 `memo.settings.EMBEDDING_BATCH_SIZE=1`，调整后重启相关进程。先查 SQL 分块及两侧索引状态，再决定是否补偿，见[失败边界](../../docs/模块文档/配置与记忆/Memo向量化与分块复测.md) |

内部端与只读端的工具清单和参数见 [MCP 使用手册](<memo MCP 使用手册.md>)。离线验证可用 `../../.venv/bin/python -m pytest -q tests/test_embedding_batches.py tests/test_keyword_index.py tests/test_keyword_sql.py`。

## Worker 与流水线

```bash
python -m app.ops.cli worker
python -m app.ops.cli pipeline-status --user-id demo-user --session-id demo-session
python -m app.ops.cli pipeline-retry --user-id demo-user --session-id demo-session --stage l1
python -m app.ops.cli pipeline-retry --user-id demo-user --session-id demo-session --stage l1 --execute
python -m app.ops.cli recover --user-id demo-user --session-id demo-session
```

## Persona / Scenario

```bash
python -m app.ops.cli persona-status --user-id demo-user
python -m app.ops.cli persona-review-list --user-id demo-user
python -m app.ops.cli scenario-rollback --user-id demo-user --session-id demo-session --snapshot-path /tmp/memo/snapshots/scenarios/demo-user/xxx.json
python -m app.ops.cli persona-rollback --user-id demo-user --session-id demo-session --snapshot-path /tmp/memo/snapshots/personas/demo-user/xxx.json
```

## 诊断与回放

```bash
python -m app.ops.cli runbook
python -m app.ops.cli preflight --action reindex --user-id demo-user
python -m app.ops.cli export-diagnostic --user-id demo-user --session-id demo-session --output /tmp/memo-diagnostic
python -m app.ops.cli playback --user-id playback-user --session-id playback-session
python -m app.ops.cli playback-history --user-id playback-user --session-id playback-session
```
