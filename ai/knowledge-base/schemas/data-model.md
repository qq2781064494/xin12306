# 数据模型与唯一事实来源

## 已落地字段

### Source

文件：`../data/sources.json`。

| 字段 | 含义 |
| --- | --- |
| `source_id`、`title`、`url` | 来源身份与原地址 |
| `snapshot`、`sha256` | 下载文件与内容版本 |
| `topic`、`expected_faq_count` | 抽取主题和数量检查 |
| `retrieved_at` | 抓取日期 |
| `published_at`、`effective_from`、`effective_to` | 本次未知，保留 null |
| `rights` | 本次确认到的权利信息 |

抓取日期不填成生效日期。将来来源换版，新增快照与版本，不覆盖已经引用的旧快照。

### FAQ 与 EvidenceChunk

文件：`../data/processed/official_faq.jsonl` 与 `evidence_chunks.jsonl`。

FAQ 是下载页面中完整问答的结构化抽取；EvidenceChunk 是检索视图。MVP 一条 FAQ 只生成一个块，保留全部条件。两者由脚本从同一快照生成，不能分别手工维护。

| 字段 | 含义 |
| --- | --- |
| `id`、`faq_id`、`source_id` | 唯一 ID 与父来源 |
| `question`/`title`、`answer`/`text` | 官方可见问答文字，布局空白被规范化 |
| `source_locator` | FAQ 序号、HTML 起始行 |
| `source_sha256`、`answer_sha256`/`text_sha256` | 版本与抽取文本哈希 |
| `char_start`、`char_end` | 在规范化答案中的区间，不是原始 HTML 字节偏移 |
| `scope`、`topic` | 本地检索范围标签，不是官方对全部场景的适用承诺 |
| `status`、`review_status`、`review_flags` | 草稿状态、已完成的检查和专项复核项 |

`source_extracted_policy_unreviewed` 表示来源和抽取可核对，尚不表示政策现行性已审核。

### KnowledgeNote

文件：`../knowledge/K-*.md`。前置元数据使用 JSON 对象，因此也是 YAML 的合法子集，当前检查无需引入 YAML 库。

| 字段/正文区 | 含义 |
| --- | --- |
| `id`、`type`、`version`、`status` | 概念身份、版本和生命周期 |
| `scope` | 适用命名空间内的场景范围 |
| `provides` | 候选事实键，供任务查找可能的证据 |
| `facts` | 可执行事实：`key`、`text`、布尔 `when`、`faq_id`、`quote`，可选 `terminal` |
| `expansion_terms` | 确实出现在来源答案中的桥梁词 |
| `evidence` | `faq_id` 与能在对应原文找到的短引文 |
| `relations` | `requires`、`explained_by`、`exception`、`related` |
| `effective_from`、`effective_to` | 本条解释确认覆盖的时间；未知不猜 |
| `结论` | 与来源一致的简明解释 |
| `适用边界` | 前提、例外以及不能推出的结论 |
| `待核实事项` | 当前缺少依据的主张、版本和场景 |

引文校验只验证字串来自对应 FAQ，不验证解释公允性。`provides` 是检索提示，不是证明；需要执行器结合任务条件和原文判断。

### TaskContract

文件：`../retrieval/task-contracts.json`。

| 字段 | 含义 |
| --- | --- |
| `id`、`scope`、`goal` | 可处理的任务及边界 |
| `context_slots` | 用户或可信业务工具需要提供的信息 |
| `required_fact_keys` | 完成答复需要的事实 |
| `eligible_note_ids` | 当前示例可提供这些事实的笔记，不是封闭检索白名单 |
| `completion_rule` | 怎样确认信息齐全、适用、无冲突 |
| `missing_context_action` | 缺个人情况的处理 |
| `missing_evidence_action` | 找不到依据的处理 |

首版对两个登记任务实现条件检查。`match_all` 表示词组匹配，`context_patterns` 只从明确表述提取布尔值，`applicability` 为硬条件。`facts.when` 使用同样的布尔字段。中文 `completion_rule` 只供阅读，不作为代码执行。

`facts` 是人工整理的解释，必须有实际原文支持和相应政策审核。脚本检查字串与条件格式，不能证明所有自然语言解释必然由引文推出。`terminal` 表示明确的否定结论可结束当前任务，例如开车后改签不能退票。

### EvaluationCase

输入：`../data/benchmark-cases.json`；生成视图：`../data/evaluation/`。

`id`、`category`、`group`、`question`、可选 `turns`，以及 `expected_action`、`expected_faq_ids`、`key_points`、可选 `required_slots`/`expected_tool`。

生成时附加 `origin=project_authored`、`review_status=draft`、`as_of` 和 `split`。本批案例面向离线来源快照验证；正式生产验收还需业务审核后的政策案例。草稿模式结果不能当作正式答复正确率。

## 已实现的运行实体

### CodeRelease

代码来源使用独立的 `projects/<project>/sources/<source_id>/releases/<release_id>/`。控制库 `code_releases` 按来源和版本保存清单摘要，清单指向同目录 `index.sqlite` 的摘要。历史发布只读。

`source-snapshot-3` 的 `files` 保存路径和脱敏正文。仅当脱敏前后完全一致时 `clean=1`；`java_warnings`、`xml_warnings` 和 `sql_warnings` 用于跨次同步保留告警数。FTS5 的 `code_fts` 通过同库 `files.rowid` 取原文。每次发布重新建立全文索引，沿用旧项目权限和引用格式。详情见[源码同步复测](../../../docs/模块文档/知识库/源码同步与快照复测.md)。

### Release

当前文件：`runtime/releases/<release_id>/manifest.json`，包括 `channel`、工作流 ID、快照日期、`policy_status`、启用知识 ID、有效期、包内文件哈希。知识包保存完整来源和条目；正式审核记录另存 `policy-review.json` 并参与完整性校验。

`demo` 是技术演示发布，不生成业务审核人。正式审核绑定 `bundle_sha256`、每个条目版本、有效日期和已解决的复核标记。当前没有真实正式发布。

### SearchRun

当前文件：`runtime/queries/<trace_id>/trace.json`，保存问题、时间、已确认上下文、任务与评分器版本、`release_id`、每轮候选/评分/理由、证据父子关系、剩余缺口、停止原因、最终引用。命令显式使用 `--save-trace` 时持久化，演示命令也会保存。

当前只处理公开政策问答，不接收业务登录态或读取个人订单。接入私人业务前需要增加身份控制与 trace 脱敏；不要将个人证件信息作为公共问答文本提交。

JEV 查询额外记录 `jev_model`、提示版本、`retrieval_version`、`stop_policy`、每轮 `judgments`、`context_evidence_ids`、`seed_ids`、`keyword_queries` 和最终停止原因。单条判断的 `round_score` 与 `evidence_score` 都是当前分数，`previous_score` 仅作诊断。每轮保存 `protected_bm25_ids`、`carried_seed_ids`、实际 `pool_ids` 和未评分命中，能核查候选保留过程。

`scoring.decisions` 只记本轮实际模型请求；`reused_score_ids` 单独标识查询内精确复用，用户条件、原问题及有序证据上下文固定时才可复用。`judgments` 统计逻辑判断，评测报告的 `model_requests` 统计实际请求，两者不能混淆。`answer_completeness=not_inferred_from_retrieval_stop` 表示停止原因不证明答案完整。

评分方式使用 `requested_judge` 与 `effective_judge` 区分；自动降级时保存 `degraded`、`degradation_reason`、`degradation_detail`、`failed_round` 和 `failed_judge_trace`。配置中的鉴权密钥不保存到这些记录。

### MaintenanceItem

当前文件：`runtime/operations/queue.json`，保存 `id`、`kind`、状态、原因、问题、最近 trace、发布版本和次数。按问题、任务、停止原因去重。

来源专项复核继续以 `annotations.json` 为准，查询反馈只链接运行证据。负责人、修复版本与回归案例管理留待后续维护界面扩充。

## 生命周期

```text
来源可用 → 抽取通过 → 知识草稿 → 业务审核 → 纳入发布版本
                                            ↓
                          来源变更 / 冲突 → 待复核 → 修订版本
                                            ↓
                                      替代 / 退役
```

可编辑知识状态保留 `draft → reviewed → published → superseded/retired`。当前演示发布不改写工作笔记；服务状态以冻结发布清单为准。来源变更会阻止已有工作流继续发布；已发布历史快照保持不变。自动联网检查与停用调度尚未接入。

## 存储选择

MVP 以文件为可编辑事实来源，SQLite 保存结构表和 FTS5 派生索引；索引可按文件哈希重建。

当前 SQLite 实际只有 `metadata` 和 FTS5 `search` 表；发布成员、范围与日期过滤从冻结知识包计算，并在 SQL 限制候选数量之前应用。来源、关系、契约与运行记录以 JSON/Markdown 保存。以后需要更大规模关系查询时再建立规范化元数据表。

现有票务业务继续使用其 MySQL 5.7 数据库。未来多实例服务需要共享存储时再迁移知识元数据，避免 MVP 同时引入图数据库、向量数据库和搜索集群。
