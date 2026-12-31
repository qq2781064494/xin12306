# 工作契约：从来源到可检索知识

上传文件的登记、分类和内容加工见[文档加工契约](documents/CONTEXT.md)。下文描述固定来源包的旧流程。

本文的四阶段契约针对固定客服语料。普通查询先读渠道指针，按清单和文件状态复用最近的完整发布，站点查找不要求预先打开全文索引。用户上传文档另按可见范围复核。代码来源由 [SourceService](scripts/kb_sources.py) 构建独立发布，不能用 `runtime/releases/current-demo.json` 判定仓库同步是否完成。参阅[代码索引验证](../../docs/模块文档/知识库/源码同步与快照复测.md)。

## 输入

- `data/sources.json`：来源、快照、哈希及抓取日期。
- `data/raw/web/`：下载的网页原文。
- `data/annotations.json`：人工边界标记和候选链接。
- `data/benchmark-cases.json`：本项目编写的开发验收场景。

## 处理

1. 核对快照，抽取 FAQ 和证据块。
2. 把需要解释和关联的事实整理为 `knowledge/` 内的知识笔记。
3. 对照笔记引文检查出处，保留适用条件和未核实事项。
4. `kb.py` 执行加工、检查和发布；检索器只读固定版本，保存证据缺口及扩展记录。

## 输出

- `data/processed/`：重建的 FAQ、证据块和候选关系。
- `data/evaluation/`：与证据分开保存的测试标签。
- `knowledge/`：可人工阅读和修订的知识结构。
- `data/manifest.json`：版本、数量、哈希和数据检查结果。
- `runtime/workflows/<run_id>/`：四个阶段的产品、状态和检查。
- `runtime/releases/<release_id>/`：知识包、来源快照和 SQLite 索引。
- `runtime/queries/` 与 `runtime/operations/queue.json`：查询 trace 与待处理项。

## 检查

按 `README.md` 执行全部验证命令。数据来源检查与政策有效性审核是两项工作；演示发布保留 `pending_demo_only`，正式发布需要实际审核文件。当前没有真实正式发布。
