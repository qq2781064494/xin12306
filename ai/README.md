# AI

本分区分别维护知识库、个人记忆与多人出行 Agent。

| 目录 | 职责 | 入口 |
| --- | --- | --- |
| `knowledge-base/` | 来源快照、数据加工、知识条目、检索、发布与评测 | [运行说明](knowledge-base/README.md) |
| `agents/` | 私人委托、同行协商、增量重规划与独立 Worker | [本地演示与接入](agents/README.md) |
| `memo/` | 用户事件、分层记忆、场景、画像和证据下钻 | [记忆模块](memo/README.md) |

设计与实验统一见根目录[模块文档索引](../docs/模块文档/README.md)：[知识库](../docs/模块文档/README.md#知识库) · [同行 Agent](../docs/模块文档/README.md#同行-agent) · [配置与记忆](../docs/模块文档/README.md#配置与记忆)。

知识库可独立运行。从仓库根目录执行：

```bash
python3 ai/knowledge-base/kb.py status
python3 ai/knowledge-base/kb.py ask '儿童票有什么要求？' --channel demo
python3 -m unittest discover -s ai/knowledge-base/scripts -p 'test_*.py'
```

知识库的数据、索引和运行记录归 `knowledge-base/` 管理。同行 Agent 仅通过 12306 MCP 查询票务；记忆和检索使用各自的 MCP 契约，不能代查票务数据。
