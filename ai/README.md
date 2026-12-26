# AI

本分区集中维护知识库和未来 Agent。

| 目录 | 职责 | 入口 |
| --- | --- | --- |
| `knowledge-base/` | 来源快照、数据加工、知识条目、检索、发布与评测 | [运行说明](knowledge-base/README.md) |
| `agents/` | 预留会话、任务编排、模型调用与工具集成 | [模块边界](agents/README.md) |
| `memo/` | 用户事件、分层记忆、场景、画像和证据下钻，供未来 Agent 调用 | [记忆模块](memo/README.md) |
| `docs/` | 知识库总体方案与检索实验记录 | [文档知识库设计](docs/文档知识库设计.md) · [12306 数据集方案](docs/12306-知识库-MVP方案.md) |

知识库当前可以独立运行，Agent 尚未实现。从仓库根目录执行：

```bash
python3 ai/knowledge-base/kb.py status
python3 ai/knowledge-base/kb.py ask '儿童票有什么要求？' --channel demo
python3 -m unittest discover -s ai/knowledge-base/scripts -p 'test_*.py'
```

知识库的数据、索引和运行记录继续归 `knowledge-base/` 管理。未来 Agent 复用知识库的 `search` 入口，通过 `backend/` 提供的 HTTP 接口获取实时票务数据；票务事务与数据库访问保留在 Java 后端。
