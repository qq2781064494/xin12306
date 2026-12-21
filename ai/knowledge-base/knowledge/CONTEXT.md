# 知识加工契约：把证据转为有边界的知识

## 输入

- `../data/processed/official_faq.jsonl`：可核对的原始问答。
- `../data/processed/evidence_chunks.jsonl`：证据原文。
- `../data/annotations.json`：待复核流程和候选关系。
- `../schemas/data-model.md`：条目与状态约定。

## 处理

一个条目表达一个可复用概念。前置元数据记录来源、可提供的事实和关系，正文区分结论、适用边界、待核实事项。
原文保留在证据库；条目的短引文必须能在指定 FAQ 中找到。
跨条目链接是受审核的导航线索，不使目标条目自动成为有效证据。

## 输出

本目录中的七份 `K-*.md` 是当前可编辑知识。它们均为 `draft`。四篇任务笔记增加了 `facts`：事实键、答复文本、布尔条件和原文引用；检索器实际执行这些条件，不把中文结论直接当作程序。

`kb.py curate` 从来源生成 26 张卡片，并编译这七篇笔记到当前工作流的 `02-curate/notes/` 和 `bundle.json`。生成副本用于检查和发布，仍从本目录修订知识，不手工修改副本。

| 条目 | 职责 |
| --- | --- |
| [K-CHILD-AGE](K-CHILD-AGE.md) | 儿童年龄与票种 |
| [K-CHILD-FREE-SEAT](K-CHILD-FREE-SEAT.md) | 免费儿童单独使用席位 |
| [K-CHILD-IDENTITY](K-CHILD-IDENTITY.md) | 儿童优惠票的证件归属 |
| [K-CHANGE-COUNT](K-CHANGE-COUNT.md) | 改签次数 |
| [K-CHANGE-REFUND](K-CHANGE-REFUND.md) | 改签后的退票边界 |
| [K-REFUND-CHANNEL](K-REFUND-CHANNEL.md) | 普通网站购票的退票渠道 |
| [K-TEMP-IDENTITY](K-TEMP-IDENTITY.md) | 临时乘车身份证明 |

## 检查

从仓库的 `ai/` 目录运行 `python3 knowledge-base/scripts/check_knowledge.py`。
脚本检查 ID、原文引文、关系目标和任务引用；业务审核另外确认结论是否公允、例外是否保留、政策是否现行。不能用脚本通过替代业务审核。
