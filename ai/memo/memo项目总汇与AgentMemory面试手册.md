# memo 完整项目总汇与 Agent Memory / MCP 面试手册（源码审计版）

> 本手册参考 `OfficeMate项目总汇与RAG面试手册.md` 的写法：先给项目总览，再按“架构 -> 数据层 -> 核心算法 -> 工程接入 -> 测试 -> 面试表达”展开。内容基于 memo 当前源码和 README 审计整理，适合用于项目复盘、面试讲解、答辩准备和后续开发对齐。

---

## 0. 事实等级说明

| 等级 | 含义 | 本手册中的用法 |
|---|---|---|
| 已实现 | 源码中已有明确实现、测试或文档描述 | L0/L1/L2/L3、HostAdapter、LangGraph Demo、MCP 五工具、Streamable HTTP 接入 |
| 已接入但依赖环境 | 代码路径存在，但效果取决于外部服务、模型、数据库或配置 | MySQL、Milvus、LLM 提取、后台任务、Streamlit Demo |
| 设计约束 | README 或实现中体现为首版边界 | 首版不暴露管理员操作、不做复杂权限、不把业务逻辑复制到 MCP |
| 后续路线 | 当前项目适合继续扩展，但不应在面试中说成已完成 | 远程鉴权、多 Agent 权限隔离、更多 resources/prompts、分布式 context_key 状态 |

面试时建议把“已经做了什么”和“未来可以怎么做”分清楚。这个项目最有价值的地方不是简单保存聊天记录，而是把 Agent 的短期对话、长期偏好、场景记忆和人格摘要组织成可召回、可追踪、可接入外部 Agent 的记忆系统。

---

## 1. 项目一句话介绍

memo 是一个面向 Agent 的上下文记忆内核。它用事件溯源方式保存用户消息、助手回答、工具调用、附件和错误，再通过 L1 记忆、L2 场景、L3 Persona 三层抽象形成长期记忆，并提供 HostAdapter、LangGraph Demo 和 MCP Server，让不同 Agent 能在模型调用前获得相关上下文、在模型调用后沉淀新记忆。

如果用非常口语化的话讲：

> 这个项目相当于给 Agent 做了一个“可审计的大脑外挂”。它不是只把聊天记录塞进向量库，而是先把原始事件完整存下来，再逐层提炼成事实、偏好、项目场景和用户画像，最后在每轮对话前按问题类型召回合适的记忆。

---

## 2. 项目解决的问题

### 2.1 普通聊天记忆的痛点

普通 Agent 记忆通常有几个问题：

1. 只保存最近几轮上下文，长会话后容易丢失用户偏好和项目背景。
2. 直接把聊天内容切块进向量库，召回结果噪声大、来源不清楚。
3. 用户的长期偏好、短期任务、项目约束、原话证据混在一起。
4. 记忆写入和模型回答耦合太紧，回答慢、失败难恢复。
5. 其他 Agent 想接入时没有标准协议，只能写项目内 Python 调用。

memo 的设计就是围绕这些问题展开：

| 痛点 | memo 的处理方式 |
|---|---|
| 原始对话不可追溯 | L0 event-first，所有用户/助手/工具/错误先落事件表 |
| 记忆噪声大 | L1 只提取长期有价值的 fact/preference/constraint/goal |
| 场景背景碎片化 | L2 scenario 把多个 L1 记忆聚合成项目/任务场景 |
| 用户画像不稳定 | L3 persona 从 L2 场景生成版本化画像，并做 drift 检测 |
| 召回不可解释 | recall trace 记录路由、向量候选、关键词候选、融合结果和丢弃项 |
| 接入方式不通用 | HostAdapter 给本项目用，MCP Server 给其他本机/远程 Agent 用 |

---

## 3. 总体架构

```mermaid
flowchart TD
    U["用户 / 外部 Agent"] --> H["HostAdapter / MCP Server / Demo"]
    H --> L0["L0: MemoryEvent 原始事件层"]
    L0 --> C["EventChunk / Summary / Attachment"]
    L0 --> P["PipelineState / MemoTask 后台流水线"]
    P --> L1["L1: Memory 候选与长期记忆"]
    L1 --> L2["L2: Scenario 场景记忆"]
    L2 --> L3["L3: Persona 用户画像"]
    L0 --> R["Recall 召回引擎"]
    L1 --> R
    L2 --> R
    L3 --> R
    R --> MI["model_input 注入给模型"]
    R --> Trace["RecallTrace / memory_injection 审计"]
```

### 3.1 架构分层

| 层 | 角色 | 代表文件 | 说明 |
|---|---|---|---|
| L0 原始事件 | 保存所有可审计输入 | `app/memo/kernel.py`、`app/db/models/memory_event.py` | 不负责判断长期价值，只保证事实来源完整 |
| L1 长期记忆 | 从对话中提取结构化记忆 | `app/memo/extract.py`、`app/memo/service.py` | 偏好、事实、约束、目标 |
| L2 场景 | 把多个 L1 记忆组织成项目/任务背景 | `app/memo/scenario.py` | 场景可创建、更新、合并，有证据和热度 |
| L3 Persona | 形成用户画像和长期协作风格 | `app/memo/persona.py` | 版本化、可 drift 检测 |
| Recall | 每轮对话前召回上下文 | `app/memo/recall.py` | 路由、混合检索、RRF 融合、预算控制 |
| Adapter | 接入不同 Agent 框架 | `app/adapters/host_adapter.py`、`app/adapters/langgraph.py`、`app/adapters/mcp_server.py` | 不复制业务逻辑，只包装内核能力 |
| Ops | 观测、下钻、维护 | `app/ops/tools.py`、`app/ops/service.py`、`app/ops/cli.py` | 搜索、trace、drill-down、场景审计等 |
| Demo | 可视化验证 | `demo/streamlit_app.py`、`demo/langgraph_app.py`、`demo/mcp_client.py` | 目前已用于 MCP 协议验证 |

---

## 4. 代码地图

| 路径 | 作用 |
|---|---|
| `README.md` | 项目说明、启动方式、MCP 工具契约 |
| `pyproject.toml` | 依赖、命令入口、测试配置 |
| `app/memo/types.py` | 核心数据类型和枚举 |
| `app/memo/kernel.py` | L0 事件写入内核 |
| `app/memo/service.py` | memo 对外服务门面，串起 capture/recall/pipeline |
| `app/memo/extract.py` | L1 记忆提取、候选验证、去重 |
| `app/memo/scenario.py` | L2 场景创建、更新、合并、投影 |
| `app/memo/persona.py` | L3 persona 刷新、版本化、漂移检测 |
| `app/memo/recall.py` | 分层召回、混合检索、RRF 融合、上下文预算 |
| `app/memo/recall_trace.py` | 召回轨迹结构 |
| `app/memo/pipeline.py` | 渐进式流水线状态推进 |
| `app/memo/vector_index.py` | 向量索引封装 |
| `app/memo/storage.py` | 存储相关封装 |
| `app/adapters/host_adapter.py` | Agent 生命周期钩子：before/after/tool/error |
| `app/adapters/langgraph.py` | LangGraph 接入节点和工具 |
| `app/adapters/mcp_server.py` | MCP Server，暴露标准协议工具 |
| `demo/mcp_client.py` | Demo 侧 MCP Client |
| `demo/langgraph_app.py` | Demo 的图执行逻辑 |
| `demo/streamlit_app.py` | 可视化聊天和观测界面 |
| `examples/external_langgraph_agent.py` | 外部 LangGraph Agent 接入示例 |
| `tests/test_mcp_server.py` | MCP 协议和工具测试 |

---

## 5. L0：事件优先的记忆底座

### 5.1 L0 的核心思想

memo 的第一层不是“记忆”，而是“事件”。用户说的话、助手回答、工具调用、工具结果、错误、附件，都先进入 `memory_events`。这带来三个好处：

1. 后续 L1/L2/L3 提取错了也可以重新跑，因为原始证据还在。
2. 召回结果可以追溯到原始对话、原文 chunk 或 summary。
3. Agent 运行过程中的工具调用和错误也能成为可分析上下文。

这和很多简单 RAG 项目不同。简单 RAG 往往从“文档切块 -> embedding -> 检索”开始，而 memo 从“事件事实 -> 派生视图 -> 多层抽象”开始。

### 5.2 关键表

| 表 | 含义 |
|---|---|
| `memory_events` | 原始事件源，保存用户消息、助手消息、工具事件、错误等 |
| `conversations` | 从事件投影出来的聊天视图，方便 Demo 和查询 |
| `event_chunks` | 从事件派生出的 raw/summary/ocr chunk |
| `attachments` | 附件元数据 |
| `event_attachments` | 事件与附件的关联 |

### 5.3 MemoryEvent 关键字段

| 字段 | 说明 |
|---|---|
| `event_id` | 对外稳定事件 ID |
| `request_id` | 请求去重和幂等 |
| `user_id`、`session_id` | 用户和会话范围 |
| `turn_id`、`run_id` | Agent 一轮调用和一次执行的追踪 ID |
| `event_type` | user_message、assistant_message、tool_result、agent_error 等 |
| `actor` | user、assistant、tool、system 等 |
| `content_text` | 原始文本 |
| `content_json` | 结构化内容 |
| `content_hash` | 内容哈希，辅助去重 |
| `summary_text`、`summary_status` | 摘要内容和状态 |
| `dedupe_key` | 业务幂等键 |

### 5.4 Capture 流程

```mermaid
sequenceDiagram
    participant A as Agent / Demo / MCP
    participant K as MemoKernel
    participant DB as MySQL
    participant Q as MemoTask Queue
    A->>K: capture_event(...)
    K->>K: sanitize / idempotency / event_id
    K->>DB: insert memory_events
    K->>DB: project conversations
    K->>DB: sync attachments
    K->>DB: commit
    A->>Q: enqueue summary / embedding / extraction
```

### 5.5 面试表达

> 我没有把对话直接当成长期记忆，而是先做 L0 事件层。L0 只负责事实落库和可追溯，不负责判断什么重要。这样 L1/L2/L3 都是派生结果，后续可以重跑、回滚、审计，也能解释模型看到的上下文来自哪里。

### 本模块延伸面试题与参考答案

#### Q1：为什么不用 conversations 表做唯一事实源？

A：因为 conversations 更像聊天展示视图，适合 UI 查询，但不能完整表达 Agent 运行过程。Agent 的真实运行里不只有用户和助手消息，还有工具调用、工具结果、错误、附件、父子事件、turn_id、run_id、dedupe_key 等信息。这些信息放在 `memory_events` 里更自然。

所以 memo 把 `memory_events` 作为事实源，`conversations` 只是投影视图。这样后续 L1/L2/L3 提取错了可以重跑，UI 展示方式变了也不会影响底层事实。

#### Q2：event sourcing 对 Agent 记忆有什么好处？

A：主要有三个好处。第一是可追溯，任何长期记忆都能回到原始事件。第二是可重放，提取 prompt 或模型升级后，可以基于历史事件重新生成 L1/L2/L3。第三是可审计，如果模型回答受某条记忆影响，可以通过 `memory_injection` 和 source refs 查到来源。

这个项目的难点是不能只保存“最终记忆”，因为最终记忆可能错。先保存原始事件，后续所有记忆都作为派生结果，会更稳。

#### Q3：用户消息写入成功，但后续 L1 提取失败怎么办？

A：不会丢数据，因为 L0 已经把用户消息保存成事实源。L1 提取是派生任务，失败后可以记录任务错误并重试。这里的设计重点是把“事实捕获”和“语义提取”解耦：事实捕获必须可靠，语义提取可以异步、可重试、可替换。

如果把 L1 提取强行放到同步链路里，用户当前回答会被模型提取、向量库、数据库等多个环节拖慢或阻断。

#### Q4：附件为什么要通过 event_attachments 做关联？

A：附件和事件不是简单一列文本能表达的关系。一个事件可以带多个附件，附件本身也有文件名、类型、大小、存储位置、OCR 状态等元数据。通过 `attachments` 和 `event_attachments` 拆开，可以避免事件表膨胀，也方便后续做 OCR、摘要、chunk 和向量化。

这也是 L0 的一个难点：附件内容处理很重，但事件落库要快。所以 L0 先保存元数据和关系，具体解析走后台派生任务。

#### Q5：如果同一请求重复提交，如何避免重复写事件？

A：靠 `request_id`、`dedupe_key`、`content_hash` 和数据库约束共同保证幂等。实际 Agent 调用里，页面重复提交、网络重试、任务重跑都很常见。如果重复写入同一事件，后续 L1 会重复提取，召回时还会把重复记忆放大。

所以 L0 的难点不只是“insert 一条消息”，而是要让写入在重试场景下尽量幂等。

---

## 6. L1：长期记忆提取

### 6.1 L1 做什么

L1 从原始对话中提取长期有价值的信息。它关注的是“以后还可能用得上”的事实和偏好，而不是把所有聊天都塞进长期记忆。

当前主要类型包括：

| 类型 | 例子 |
|---|---|
| `preference` | 用户喜欢简洁回答、偏好中文解释、喜欢先给结论 |
| `fact` | 用户正在做 memo 项目，使用 Streamlit Demo |
| `constraint` | 不想暴露管理员 MCP 工具，首版只同机可信 |
| `goal` | 想把项目做成可给其他 Agent 使用的 MCP 服务 |

### 6.2 L1 的处理要点

| 机制 | 作用 |
|---|---|
| 候选提取 | 从一轮对话中生成候选记忆 |
| 质量校验 | 过滤短期、噪声、无长期价值内容 |
| source refs | 记录来源事件或证据 |
| scene_hint | 给 L2 场景聚合提供线索 |
| 向量相似去重 | 优先用 vector 相似度找近似记忆 |
| SQL fallback | 向量不可用时仍可做基础去重 |

### 6.3 为什么 L1 不直接等于 RAG chunk

RAG chunk 是原文片段，适合回答“原话是什么”。L1 memory 是从原文中抽象出的长期事实，适合回答“用户偏好是什么”“这个项目有什么约束”。

二者都需要，但用途不同：

| 内容 | 粒度 | 用途 |
|---|---|---|
| raw chunk | 原文片段 | 找证据、引用、具体上下文 |
| summary chunk | 摘要片段 | 快速理解一段事件 |
| L1 memory | 结构化事实 | 长期召回、跨会话记忆 |

### 6.4 面试表达

> L1 是从 L0 事件中提取出来的长期记忆，不是简单 embedding。它会做类型区分、长期价值过滤、来源追踪和去重。这样召回时可以优先拿稳定的结构化记忆，而不是每次都从原始聊天里碰运气。

### 本模块延伸面试题与参考答案

#### Q1：L1 提取失败会不会影响用户当前回答？

A：一般不会影响当前回答。当前回答强依赖的是用户消息 capture 和 recall，而 L1 提取属于长期记忆沉淀，通常异步执行。即使本轮 L1 提取失败，L0 原始事件已经落库，后续可以重试。

这背后的工程取舍是：不能为了“立刻提取长期记忆”牺牲用户当前响应延迟。

#### Q2：什么样的信息不应该进入 L1？

A：一次性寒暄、临时任务要求、无长期价值的闲聊、未经确认的推断、敏感隐私，以及很快会过期的信息都不应该进入 L1。比如“今天先简单说”可能只是本轮要求，不一定代表用户长期偏好。

L1 的难点不是让 LLM 总结内容，而是判断这条内容未来是否仍有使用价值。

#### Q3：向量库挂了 L1 去重还能不能跑？

A：可以降级跑。向量相似度适合找语义近似记忆，但系统不能完全依赖向量库。memo 保留 SQL fallback，可以做基础匹配和去重，只是质量会比向量路径下降。

这个设计的意义是：向量库是增强组件，不是系统事实源，也不应该成为整个写入链路的单点故障。

#### Q4：L1 如何防止重复记忆越积越多？

A：先用向量相似度查找已有近似记忆，再用 SQL fallback 做基础匹配。如果发现表达的是同一个长期事实，就更新或合并，而不是新增。重复记忆会在召回时互相强化，让模型误以为这是多条不同证据，所以必须控制。

#### Q5：L1 和 event summary 的区别是什么？

A：event summary 是对某个事件的摘要，仍然贴近原始对话；L1 是长期有价值的结构化记忆，会被分类成 preference、fact、constraint、goal 等。比如“用户问 MCP 怎么启动”可以是 summary；“用户正在把 memo 改造成 MCP 服务”才更像 L1 goal/fact。

#### Q6：L1 的最大难点和解决方案是什么？

A：最大难点是 LLM 容易过度提取，把短期上下文写成长期记忆。解决方案是把 LLM 输出当候选，而不是最终真理；候选还要经过长期价值过滤、类型校验、source refs 绑定和去重。这样可以减少记忆污染。

---

## 7. L2：Scenario 场景记忆

### 7.1 L2 做什么

L2 把多个 L1 记忆组织成“场景”。场景可以理解为项目、任务、长期主题或协作背景。

例如用户围绕 memo 项目反复讨论：

1. 是否需要 MCP。
2. MCP 暴露哪些工具。
3. Demo 如何验证。
4. stdio 与 Streamable HTTP 的取舍。
5. 其他 Agent 如何接入。

这些单点记忆最终可以聚合成一个“memo 项目 MCP 接入场景”。

### 7.2 Scenario 数据

| 字段 | 说明 |
|---|---|
| `title` | 场景标题 |
| `summary` | 场景摘要 |
| `source_memory_ids` | 来源 L1 记忆 |
| `scenario_type` | 场景类型 |
| `heat` | 热度 |
| `evidence_count` | 证据数量 |
| `last_touched_at` | 最近触达时间 |
| `status` | active/archived 等 |
| `embedding_status` | 向量状态 |

### 7.3 场景动作

`ScenarioPayload` 支持的动作包括：

| 动作 | 说明 |
|---|---|
| `create` | 创建新场景 |
| `update` | 更新已有场景 |
| `merge` | 合并相近场景 |

### 7.4 文件投影

memo 的 L2 场景不仅在 MySQL 中保存，还会投影到 sandbox 文件：

| 投影文件 | 作用 |
|---|---|
| `scenario_blocks/{user_id}/scene_index.json` | 用户场景索引 |
| `scenario_blocks/{user_id}/{id}-{safe_title}.md` | 单个场景块 |

这里要注意：文件投影是为了白盒观测和人工检查，MySQL 仍然是事实源。

### 7.5 面试表达

> L2 解决的是“记忆碎片化”的问题。单条 L1 记忆只能说明一个事实，但 Agent 真正需要的是任务背景。Scenario 会把多个长期记忆聚合成一个可更新的场景，让模型在后续对话里快速恢复项目上下文。

### 本模块延伸面试题与参考答案

#### Q1：为什么需要 L2，直接召回多条 L1 不行吗？

A：多条 L1 是碎片，缺少组织结构。一个项目背景可能由很多轮对话组成，单独召回几条 L1 会让模型看到零散事实，但不一定理解它们之间的关系。L2 scenario 把多个 L1 聚合成一个任务或项目场景，能更快恢复上下文。

可以这样概括：L1 回答“有哪些事实”，L2 回答“这些事实共同描述了什么场景”。

#### Q2：场景合并怎么避免误合并？

A：不能只看关键词或向量相似度。两个场景都提到 MCP，不代表它们是同一个项目。需要结合 source_memory_ids、session、时间线、标题摘要语义、heat、evidence_count 等信号。高风险 merge 还应该保留操作记录，方便 review 或 rollback。

L2 的难点就是场景边界：项目会跨会话延续，也会在同一会话里混杂。

#### Q3：heat 和 evidence_count 可以怎么用？

A：`heat` 表示近期活跃度，帮助系统优先召回当前正在推进的场景；`evidence_count` 表示场景有多少来源支撑，帮助判断可靠性。相似但很久没碰的旧场景，不一定比近期反复讨论的场景更重要。

#### Q4：场景文件投影和数据库事实源是什么关系？

A：MySQL 仍然是事实源，文件投影只是白盒观测和人工检查用的视图。场景写成 markdown 后，开发者可以直观看到系统理解的项目背景，方便 debug 和 demo，但不能把文件当唯一真实状态。

#### Q5：用户切换项目时如何避免召回错场景？

A：要综合 query 语义、session_id、时间、场景标题、source memory、heat 等信号，不能只靠 session。用户可能跨会话延续同一个项目，也可能一个会话里谈多个项目。更稳的做法是语义相关性为主，session/recency/heat 为辅，再用上下文预算限制注入。

#### Q6：L2 的最大难点和解决方案是什么？

A：最大难点是场景边界和误合并。解决方案是让 scenario 成为可创建、可更新、可合并的实体，并保留来源记忆、热度、证据数和操作审计。这样场景不是一次性聚类结果，而是可演化、可检查的长期背景。

---

## 8. L3：Persona 用户画像

### 8.1 L3 做什么

L3 是更高层的用户画像，主要总结用户长期稳定的偏好、协作方式、表达习惯和工作风格。

它不是每轮都生成，而是根据 L2 场景和高价值 L1 记忆周期性刷新。

### 8.2 Persona 数据

| 字段 | 说明 |
|---|---|
| `user_id` | 用户 |
| `version` | 画像版本 |
| `content` | 画像正文 |
| `source_scenario_ids` | 来源场景 |
| `status` | 状态 |
| `embedding_status` | 向量状态 |

### 8.3 为什么 L3 要版本化

用户长期偏好会变化。如果 persona 每次覆盖，系统就很难解释“为什么现在的画像变了”。版本化可以支持：

1. 对比新旧 persona。
2. 观察用户偏好漂移。
3. 出现错误时回退。
4. 面向管理员或用户做 review。

### 8.4 Drift 检测

persona 刷新时会做类似以下判断：

| 指标 | 作用 |
|---|---|
| 文本相似度 | 判断新旧画像变化程度 |
| 长度变化 | 发现异常膨胀或过度缩短 |
| 片段 diff | 找出新增/删除的关键描述 |

高 drift 可以触发注意或 review，而不是默默覆盖用户画像。

### 8.5 面试表达

> L3 persona 是从 L2 场景中沉淀出来的长期用户画像。它比 L1 更抽象，比 L2 更稳定。为了避免画像漂移不可控，我做了版本化和 drift 检测，这样用户偏好变化可以被审计，而不是黑盒覆盖。

### 本模块延伸面试题与参考答案

#### Q1：Persona 为什么主要依赖 L2，而不是直接依赖所有 L1？

A：因为 L2 已经把碎片记忆组织成较稳定的场景，噪声比原始 L1 更低。直接从所有 L1 生成 persona，容易把临时任务或低价值事实写进用户画像。L2-primary 相当于先经过场景筛选，再总结长期用户特征。

#### Q2：用户画像错误会带来什么风险？

A：Persona 是高层记忆，可能影响很多轮回答。错误 L1 只在被召回时影响模型，但错误 persona 可能长期改变回答风格和判断。例如错误认为用户喜欢极简回答，后续解释都可能变得不够详细。

所以 persona 的写入门槛应该比普通 memory 更高。

#### Q3：Drift 检测有什么意义？

A：drift 检测用于发现 persona 是否发生异常变化。用户偏好会变化，但突然大幅变化可能来自提取错误、异常输入或模型幻觉。通过文本相似度、长度变化和片段 diff，可以把高风险变化标出来，而不是静默覆盖长期画像。

#### Q4：Persona 应该每轮刷新吗？

A：不应该。每轮刷新成本高，也容易被短期上下文污染。更合理的是积累足够 L2 场景变化后，按阈值或时间间隔异步刷新。长期画像应该相对稳定，而不是被每句话摇动。

#### Q5：用户如何要求删除或更正 persona？

A：应该支持记忆治理：用户可以查看 persona 来源，删除或更正相关 L1/L2，再触发 persona refresh。彻底删除时还要处理向量索引和派生数据，避免被删除的信息继续通过高层摘要残留。

#### Q6：L3 的最大难点和解决方案是什么？

A：最大难点是高层画像容易过度推断，而且一旦错误影响范围很大。解决方案是 L2-primary、版本化、drift 检测、source_scenario_ids 和较低刷新频率。后续生产化还需要用户 review 和敏感信息过滤。

---

## 9. Recall：分层召回与上下文注入

### 9.1 Recall 的输入输出

每轮模型调用前，memo 会根据用户问题做 recall。

输入一般包括：

| 输入 | 说明 |
|---|---|
| `user_id` | 用户范围 |
| `session_id` | 会话范围 |
| `query` | 当前用户消息 |
| `limit/budget` | 召回数量和上下文预算 |

输出一般包括：

| 输出 | 说明 |
|---|---|
| `model_input` | 注入给模型的最终上下文 |
| `memory_ids` | 命中的 L1 记忆 |
| `scenario_ids` | 命中的 L2 场景 |
| `raw_event_ids/chunk_ids` | 命中的原文证据 |
| `trace` | 路由、候选、融合、裁剪过程 |
| `quality/fallback` | 召回质量和降级信息 |

### 9.2 路由类型

memo 会先判断问题大致属于哪种召回需求：

| 路由 | 适合的问题 |
|---|---|
| `persona_query` | 用户偏好、风格、长期习惯 |
| `scenario_query` | 项目背景、约束、任务上下文 |
| `fact_query` | 之前说过的事实、结论、总结 |
| `evidence_query` | 原话、证据、具体出处 |

典型关键词：

| 路由 | 关键词倾向 |
|---|---|
| evidence | 原话、原文、证据、具体、哪一句、出处、证明 |
| scenario | 约束、限制、必须、不要、保留、项目、背景 |
| persona | 偏好、风格、习惯、喜欢、协作、注释、解释 |
| fact | 事实、结论、记得、总结、信息、之前说 |

### 9.3 分层预算

不同路由会给不同层级分配不同召回数量。比如：

| 路由 | persona | scenario | memory | summary | raw |
|---|---:|---:|---:|---:|---:|
| persona_query | 1 | 1 | 2 | 1 | 0 |
| scenario_query | 1 | 2 | 3 | 2 | 1 |
| fact_query | 0 | 1 | 3 | 2 | 2 |
| evidence_query | 0 | 1 | 2 | 2 | 4 |

这体现了一个很关键的设计：不是所有问题都用同一种召回策略。问“我喜欢什么风格”时应该偏向 persona；问“原话怎么说”时应该偏向 raw chunk。

### 9.4 混合检索

memo 的召回不是只靠向量，也不是只靠关键词，而是组合：

| 通道 | 作用 |
|---|---|
| vector lane | 找语义相似内容 |
| keyword lane | 找关键词明确匹配内容 |
| SQL fallback | 外部索引不可用时仍可工作 |
| RRF fusion | 融合多个候选排序 |

RRF 以名次而非原始分数融合不同检索器。向量与关键词索引先取各自的全局 top_k，再通过[同一分层限额](app/integrations/hit_limits.py)控制类别数量。默认 `like_bm25` 和 MySQL FULLTEXT 共用窄字段候选查询；事件候选足够时复用它们筛选摘要，不足再补查，两个层次独立评分。其他路径见[关键词索引对照](../../docs/模块文档/配置与记忆/Memo关键词索引与更新复测.md)和[原文窗口](../../docs/模块文档/配置与记忆/Memo请求性能复测.md)。

### 9.5 上下文组装

召回结果最终会被组装成 `model_input`。默认上下文预算会按层分配，大致包括：

| 层 | 默认预算倾向 |
|---|---|
| persona | 用户长期画像 |
| scenario | 当前项目/任务背景 |
| memory | 结构化长期记忆 |
| summary | 事件摘要 |
| raw_chunk | 原始证据 |
| task_context | 当前任务上下文 |

如果高层已经覆盖某些 L1，系统会丢弃重复项，避免模型输入里同一个事实反复出现。

### 9.6 memory_injection 事件

每次 recall 后，memo 还会写入一个 `memory_injection` 事件，记录本轮模型看到了哪些记忆。这很重要：

1. 方便 debug 模型为什么这样回答。
2. 可以分析召回质量。
3. 能追踪某条错误记忆是否影响了回答。
4. 后续可以做评估和回放。

### 9.7 面试表达

> Recall 是这个项目的核心工程点之一。它先判断用户问题更像 persona、scenario、fact 还是 evidence，再分别召回 L3/L2/L1/summary/raw chunk。底层采用向量和关键词混合检索，通过 RRF 融合候选，最后按上下文预算组装成 model_input，并写 memory_injection 事件做审计。

### 本模块延伸面试题与参考答案

#### Q1：为什么不能所有问题都用同一个 top-k？

A：因为不同问题需要不同层级的记忆。问“我喜欢什么回答风格”时，应该优先召回 persona 和 preference；问“刚才原话是什么”时，应该优先召回 raw chunk 和 summary。统一 top-k 容易拿到语义相似但用途不对的内容。

Recall 的难点不是“搜到相似内容”，而是“按当前问题意图搜到正确层级的内容”。

#### Q2：RRF 相比直接加权分数有什么好处？

A：向量相似度和关键词/BM25 分数不在同一尺度上，直接加权很容易失真。RRF 按不同检索器里的排名融合，不要求分数可比。多个通道都排得靠前的候选，最终更容易排前。

这很适合 memo，因为它同时有 vector lane、keyword lane 和 SQL fallback。

#### Q3：向量召回和关键词召回各有什么缺点？

A：向量召回懂语义，但容易漏专有名词、精确 ID、工具名；关键词召回能抓精确词，但不理解同义表达。比如“写作偏好”和“回答风格”语义接近，向量更强；而“memo_before_turn”这种工具名，关键词更可靠。

所以 memo 用混合检索，而不是押注单一路径。

#### Q4：如何避免召回结果撑爆上下文窗口？

A：先按 route 决定各层召回数量，再按上下文预算分配 persona、scenario、memory、summary、raw_chunk。组装时还会去掉高层已覆盖的低层重复项，并记录 dropped IDs，方便后续调参。

#### Q5：模型回答错了，如何判断是不是召回导致的？

A：先看本轮 `memory_injection`，确认模型到底看到了哪些记忆；再看 recall trace，检查 route、候选、融合排序和被裁剪内容；最后 drill-down 到来源事件，判断错误来自原文、提取、召回还是模型生成。

#### Q6：Recall 的最大难点和解决方案是什么？

A：最大难点是相关性、层级和上下文预算三者同时约束。解决方案是 route + 分层召回 + 混合检索 + RRF 融合 + budget 裁剪 + trace 审计。这样既能提高命中率，也能解释模型为什么看到了这些内容。

---

## 10. 渐进式流水线

### 10.1 为什么需要后台流水线

用户发一句话后，系统要做很多事情：

1. 保存用户消息。
2. 保存助手消息。
3. 生成 summary。
4. 生成 embedding。
5. 提取 L1。
6. 聚合 L2。
7. 刷新 L3。

如果全部同步执行，用户每轮都会等很久。所以 memo 把“必须同步完成的”和“可以后台完成的”分开。

### 10.2 同步与异步边界

| 阶段 | 是否同步 | 原因 |
|---|---|---|
| capture user message | 同步 | 用户消息必须先成为事实源 |
| recall | 同步 | 模型当前回答需要上下文 |
| capture assistant message | 同步 | 回答需要落库 |
| summary/embedding/L1/L2/L3 | 多数异步 | 不应阻塞当前回答 |

### 10.3 MemoTask

后台任务包括：

| 任务 | 作用 |
|---|---|
| `extract_l1` | 提取长期记忆 |
| `build_l2` | 构建/更新场景 |
| `refresh_persona` | 刷新用户画像 |
| `embed_event_chunks` | 原始 chunk 向量化 |
| `embed_event_summary` | 摘要向量化 |
| `embed_memory` | L1 向量化 |
| `embed_scenario` | L2 向量化 |
| `embed_persona` | L3 向量化 |
| `reindex_vectors` | 重建向量索引 |
| `summarize_event` | 事件摘要 |

### 10.4 PipelineState

`memo_pipeline_states` 记录用户/会话的流水线状态，包括：

| 字段类型 | 作用 |
|---|---|
| 计数 | 已处理 turn、memory、scenario 等 |
| cursor | 最近处理到哪个 event/memory/scenario/persona |
| pending | 当前是否有待处理任务 |
| failed stage/error | 最近失败阶段和错误 |

### 10.5 面试表达

> memo 把在线链路和后台记忆沉淀分开。当前回答只强依赖 capture 和 recall，L1/L2/L3 的提取通过任务队列渐进执行。这样回答延迟可控，失败也可以通过 task 状态和 pipeline cursor 恢复。

### 本模块延伸面试题与参考答案

#### Q1：为什么 L1 提取不放在模型回答前同步执行？

A：因为 L1 提取依赖模型、数据库、向量索引和质量校验，如果同步执行，会显著增加回答延迟，也会扩大失败面。当前回答通常只需要已有记忆和当前用户输入，本轮新产生的长期记忆可以在后台沉淀，下一轮再使用。

这就是在线链路和长期记忆链路的边界。

#### Q2：后台任务失败如何恢复？

A：L0 原始事件已经落库，所以后台任务失败不会丢事实。任务状态和 pipeline state 会记录失败阶段、错误和处理游标，后续可以 retry 或 reconcile。关键是派生任务要尽量幂等，重复执行也不产生重复 memory 或重复向量。

#### Q3：pipeline cursor 有什么作用？

A：cursor 记录流水线处理到哪里，比如最后处理的 event、memory、scenario 或 persona。它可以避免每次全量扫描，也方便失败后从上次位置继续。

#### Q4：如何避免重复执行同一个任务？

A：通过任务状态、唯一键、业务 ID、pipeline cursor 和写入前检查保证幂等。工程上不一定追求严格 exactly-once，更现实的是 at-least-once + 幂等处理。

#### Q5：如果用户连续快速发消息，流水线如何保持一致？

A：用户消息和助手消息先进入 L0，保证事实顺序和 turn/run 可追踪。后台任务根据 cursor 和阈值渐进处理，不要求每条消息立刻生成 L1/L2/L3。这样系统可以接受短暂延迟，但最终会把记忆沉淀补齐。

#### Q6：Pipeline 的最大难点和解决方案是什么？

A：最大难点是在线延迟和最终一致性的平衡。解决方案是同步 capture/recall，异步 summary、embedding、L1/L2/L3，并用 task 状态、pipeline cursor、失败记录和重试机制保证恢复能力。

---

## 11. HostAdapter：给 Agent 生命周期挂记忆

### 11.1 HostAdapter 做什么

`HostAdapter` 是 memo 给普通 Agent 框架使用的适配层。它把 Agent 一轮调用拆成几个钩子：

| 钩子 | 作用 |
|---|---|
| `before_model_call` | 记录用户消息、执行 recall、生成 model_input |
| `after_model_call` | 记录助手回答、结束 turn、触发后续流水线 |
| `on_tool_call` | 记录工具调用 |
| `on_tool_result` | 记录工具结果 |
| `on_error` | 记录 Agent 错误 |

### 11.2 HostTurnContext

`before_model_call` 会返回一个上下文对象，里面通常包含：

| 字段 | 说明 |
|---|---|
| `user_id`、`session_id` | 当前用户和会话 |
| `turn_id`、`run_id` | 当前轮次和运行 ID |
| `model_input` | 注入模型的上下文 |
| `recall` | 召回结果 |
| `user_record` | 用户消息落库结果 |

这个 context 会在 `after_model_call` 时继续使用，保证“模型前召回”和“模型后沉淀”属于同一轮。

### 11.3 HookPolicy

HostAdapter 支持不同策略：

| 模式 | 作用 |
|---|---|
| `capture` | 正常捕获并进入记忆流水线 |
| `audit` | 偏审计用途 |
| `skip` | 跳过某些捕获 |

### 11.4 面试表达

> HostAdapter 把记忆系统接到了 Agent 生命周期上。模型调用前，它保存用户消息并召回上下文；模型调用后，它保存助手回答并触发记忆流水线。这样业务 Agent 不需要懂 L0/L1/L2/L3 的细节，只要在 before/after 钩子里接入即可。

### 本模块延伸面试题与参考答案

#### Q1：为什么要有 HostTurnContext？

A：因为 before 和 after 之间需要共享同一轮对话的状态，包括 user_id、session_id、turn_id、run_id、recall、model_input 和用户消息记录。没有 HostTurnContext，就很难保证用户输入、模型输入、助手输出和后续流水线属于同一条可审计链路。

#### Q2：如果 after_model_call 失败，context 怎么处理？

A：用户消息和 recall 已经在 before 阶段记录，after 失败时应该记录错误或保留上下文用于重试。具体到 MCP，after 失败会保留 context_key，避免 client 重试时重新 before 导致重复用户消息。

#### Q3：工具调用为什么也要进入记忆事件？

A：Agent 的真实行为不只有自然语言。工具调用说明 Agent 采取了什么行动，工具结果可能包含重要事实，错误事件能解释任务为什么失败。如果不记录这些，后续 debug 和记忆追溯会缺关键证据。

#### Q4：HookPolicy 有什么实际意义？

A：不同场景下不一定都要完整捕获。有的调用需要正常进入记忆，有的只做审计，有的可能要跳过。HookPolicy 可以让同一套 adapter 支持 capture、audit、skip 等不同策略。

#### Q5：HostAdapter 和 MCP Server 的关系是什么？

A：HostAdapter 是核心接入层，MCP Server 是协议适配层。MCP 工具调用最终仍然走 HostAdapter/MemoService，不复制业务逻辑。这样内部 Agent 和外部 Agent 使用的是同一套记忆行为。

#### Q6：HostAdapter 的最大难点和解决方案是什么？

A：最大难点是把一轮 Agent 调用里的用户输入、模型输出、工具调用、错误都串到同一个 turn/run。解决方案是 HostTurnContext + before/after/tool/error hooks，让生命周期可追踪、可审计。

---

## 12. LangGraph Demo

### 12.1 Demo 的作用

Demo 不是核心业务逻辑，而是验证和观察 memo 的窗口。它主要展示：

1. 用户消息如何进入 L0。
2. recall 命中了哪些记忆。
3. 模型输入是什么。
4. 回答后是否触发 L1/L2/L3 流水线。
5. MCP 模式下是否真的走协议调用。

### 12.2 LangGraph 接入方式

`app/adapters/langgraph.py` 提供：

| 能力 | 说明 |
|---|---|
| `before_model_state` | 把 memo recall 注入 LangGraph state |
| `build_capture_node` | 在图节点里保存助手输出 |
| `build_extract_node` | 在图里触发或排队提取 |
| `build_tools` | 暴露 memory/conversation/trace/drilldown 工具 |

### 12.3 Demo 的验证价值

Demo 可以用来验证：

| 验证点 | 观察方式 |
|---|---|
| 召回是否生效 | 看 model_input 和 recall IDs |
| MCP 是否生效 | 看 MCP 工具名、参数、结果、耗时 |
| 落库是否一致 | 对比 direct/MCP 或查看数据库 |
| 后台任务是否触发 | 看 task/pipeline 状态 |

当前项目已经按你的要求把 Demo 改成 MCP 方向使用，核心验证路径是通过 `demo/mcp_client.py` 连接 `app/adapters/mcp_server.py`，而不是直接在 Demo 内部调用 Python service。

### 本模块延伸面试题与参考答案

#### Q1：Demo 为什么不能代替协议测试？

A：Demo 适合人工观察，但它依赖 UI、模型、环境变量和数据库状态，不够稳定。协议测试应该启动真实 MCP Server，通过官方 Client 做 initialize、list_tools、call_tool，才能证明协议层真的可用。

#### Q2：LangGraph state 里应该放什么，不应该放什么？

A：应该放当前图执行需要的状态，比如 model_input、recall IDs、turn_id、run_id、trace 引用等。不应该把底层数据库 session、完整 service 对象或不可序列化的大对象塞进去。状态越清晰，图越容易调试和复用。

#### Q3：Demo 里如何确认真的走了 MCP？

A：看右侧观测区是否出现 MCP 工具调用记录、参数、结果和耗时；看 trace transport 是否显示 `mcp_streamable_http`；关闭 MCP Server 后，Demo 应该报连接错误，而不是继续 direct 调用。

#### Q4：Demo 和 examples/external_langgraph_agent.py 有什么区别？

A：Demo 是可视化验证环境，重点是展示召回、模型输入、工具调用和协议错误；external example 更像给其他开发者看的最小接入样例，说明外部 LangGraph Agent 怎么使用 memo。

#### Q5：如果换成别的 Agent 框架，需要重写哪些部分？

A：不需要重写 L0/L1/L2/L3 和 MemoService。需要重写的是框架适配层：把新框架的 before/after/tool/error 生命周期映射到 HostAdapter，或者由可信调用方接入内部 MCP；同行只使用受限搜索。

#### Q6：Demo 的最大难点和解决方案是什么？

A：最大难点是用户很难判断“到底有没有走真实 MCP”。解决方案是在 Demo 里展示 MCP tool trace、参数、结果、耗时和协议错误，并通过关闭 MCP Server 的反向验证确认没有 direct fallback。

---

## 13. MCP 接入设计

### 13.1 为什么做 MCP

MCP 的价值是让 memo 不只服务自己的 Demo，而是变成其他 Agent 也能调用的标准记忆服务。

没有 MCP 时，其他 Agent 要使用 memo，需要：

1. 知道项目内部 Python 包结构。
2. 直接 import `MemoService` 或 `HostAdapter`。
3. 跟 memo 运行在同一个 Python 环境里。
4. 自己处理 before/after 的上下文生命周期。

有 MCP 后，其他 Agent 只需要按协议调用工具：

1. 初始化 MCP 会话。
2. `list_tools` 发现工具。
3. `call_tool` 调用 `memo_before_turn` 等工具。
4. 通过返回的 `context_key` 串起一轮对话。

### 13.2 当前 MCP 形态

当前项目 MCP Server 位于：

`app/adapters/mcp_server.py`

它的原则是：

1. 只做协议适配。
2. 会话和记忆工具复用 `MemoHostAdapter` 与 `MemoOpsService`，图来源查询调用 Neo4j 存储。
3. 不复制 L0/L1/L2/L3 业务逻辑。
4. stdout/HTTP 响应只承载协议结果，应用日志不能污染协议。
5. 当前主验证方式是 Streamable HTTP。

### 13.3 内部服务七个工具与会员只读入口

| 工具 | 作用 |
|---|---|
| `memo_before_turn` | 保存用户消息、执行 recall、返回 model_input 和 context_key |
| `memo_after_turn` | 保存助手回答、完成 turn、触发记忆流水线 |
| `memo_memory_search` | 搜索 L1 长期记忆 |
| `memo_conversation_search` | 搜索历史会话/事件 |
| `memo_drill_down_memory` | 对某条 memory 下钻查看来源证据 |
| `memo_graph_lineage` | 查询图节点的来源路径 |
| `memo_memory_conflicts` | 查询 L1 自动冲突裁决 |

这七项属于受信内部进程。同行用独立的[会员只读入口](app/adapters/member_mcp.py)，不复用内部工具目录，只能按本人授权会话查有效 L1。

### 13.4 一轮 MCP 调用链

```mermaid
sequenceDiagram
    participant Agent as External Agent
    participant MCP as memo MCP Server
    participant Host as MemoHostAdapter
    participant Model as LLM
    Agent->>MCP: memo_before_turn(user_id, session_id, message)
    MCP->>Host: before_model_call(...)
    Host-->>MCP: HostTurnContext + model_input
    MCP-->>Agent: context_key + model_input + recall_ids
    Agent->>Model: call model with model_input
    Model-->>Agent: assistant_output
    Agent->>MCP: memo_after_turn(context_key, assistant_output)
    MCP->>Host: after_model_call(context, assistant_output)
    Host-->>MCP: capture result
    MCP-->>Agent: ok
```

### 13.5 context_key 生命周期

MCP 是无状态协议调用，但 memo 的一轮对话需要在 before 和 after 之间共享 `HostTurnContext`。所以 Server 进程内维护：

`context_key -> HostTurnContext`

生命周期：

| 阶段 | 行为 |
|---|---|
| before 成功 | 生成 context_key，并保存 HostTurnContext |
| after 成功 | 完成助手消息写入，删除 context_key |
| after 失败 | 保留 context_key，方便重试 |
| key 不存在 | 返回明确协议错误 |

注意：当前这个设计适合单进程服务。未来如果做多 worker 或远程部署，context_key 状态应该放到 Redis/数据库，或者改成可序列化上下文。

### 13.6 Streamable HTTP 是什么

Streamable HTTP 是 MCP 的一种传输方式。它不像 stdio 那样要求 client 启动一个本地子进程，而是让 MCP Server 作为 HTTP 服务运行，Client 通过一个 HTTP endpoint 通信。

对本项目来说：

| 传输 | 特点 | 适合场景 |
|---|---|---|
| stdio | Client 启动 Server 子进程，通过 stdin/stdout 传协议消息 | 本机 CLI、桌面 Agent、最简单私有集成 |
| Streamable HTTP | Server 独立运行，Client 通过 HTTP endpoint 调用 | Demo、多个本机 Agent 共用、未来远程化 |

本工程的模板地址为 `http://127.0.0.1:8012/mcp`。客户端从 `services.memo.url` 与 `memo.server.path` 组装完整地址；会员委托另用 `127.0.0.1:8014/mcp`。见[两种 MCP 的配置与参数](<memo MCP 使用手册.md>)。

### 13.7 面试表达

> 内部服务保留对话前后处理、记忆搜索、历史搜索、证据下钻五项核心能力，另提供图来源和冲突查询。同行应用只获授权的私人记忆搜索，不能下钻原对话。

### 本模块延伸面试题与参考答案

#### Q1：为什么首版只暴露五个工具？

A：因为这五个工具覆盖了普通 Agent 使用记忆的最小闭环：模型前召回、模型后沉淀、主动搜索长期记忆、搜索历史对话、下钻证据。首版先把核心闭环做稳，比一次暴露大量管理工具更安全。

#### Q2：为什么不把 cleanup、rollback、reindex 暴露给普通 Agent？

A：这些是管理员能力，风险很高。普通 Agent 如果能 cleanup 或 rollback，可能误删用户记忆；如果能 reindex，可能触发昂贵任务或影响索引稳定性。所以它们应该留在 Ops/CLI 或受控管理员界面里。

#### Q3：context_key 为什么不能直接让 client 自己构造？

A：context_key 代表 server 内部保存的 HostTurnContext。如果 client 自己构造，就可能伪造 turn、篡改 user/session 或重复提交。正确做法是 before 成功后由 server 生成 key，after 时只拿这个 key 找回上下文。

#### Q4：stdio 和 Streamable HTTP 怎么选？

A：stdio 适合本机单 Agent，client 直接启动 server 子进程，不需要端口；Streamable HTTP 适合独立 server、多 client 共用、Demo 验证和未来远程化。当前项目为了让 Demo 明确走协议，选择 Streamable HTTP 更直观。

#### Q5：远程 MCP 需要补哪些安全措施？

A：至少要补鉴权、user_id 与认证身份绑定、HTTPS、Origin 校验、rate limit、tool allowlist 和审计日志。远程环境下不能信任 client 传入的 user_id，否则会有跨用户读取记忆的风险。

#### Q6：MCP 的最大难点和解决方案是什么？

A：最大难点是 before 和 after 跨两次协议调用，但它们必须共享同一个 HostTurnContext。解决方案是 server 维护 `context_key -> HostTurnContext`，before 成功保存，after 成功删除，after 失败保留以便重试。后续多实例部署时需要把这个状态外置到 Redis 或数据库。

---

## 14. Streamable HTTP 启动与验证

### 14.1 启动 MCP Server

从仓库根目录执行 `.venv/bin/python tools/devctl start --services memo`。首次启动前按[统一配置入口](../../config/README.md)安装依赖并核对引导和服务配置。单独启动内部端也可在 `ai/memo/` 执行 `../../.venv/bin/python -m app.adapters.mcp_server`，两种方式选一。

### 14.2 启动 Demo

另开一个终端：

```bash
cd ai/memo
../../.venv/bin/python -m streamlit run demo/streamlit_app.py
```

### 14.3 如何知道 Demo 用的是 MCP

可以看三点：

1. Demo 右侧观测区出现 MCP 工具调用记录。
2. trace 中 transport 显示类似 `mcp_streamable_http`。
3. 关闭 MCP Server 后，Demo 的 memo 调用会报 MCP 连接错误，而不是继续直接调用 Python。

### 14.4 最小协议验证代码

```python
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async with streamablehttp_client("http://127.0.0.1:8012/mcp") as (read_stream, write_stream, _):
    async with ClientSession(read_stream, write_stream) as session:
        await session.initialize()
        tools = await session.list_tools()
        result = await session.call_tool(
            "memo_memory_search",
            {
                "user_id": "u1",
                "query": "写作偏好",
                "limit": 5,
            },
        )
```

这段代码不是业务代码，而是一个 MCP Client 调用示例。它证明 client 并没有 import memo 内部 Python service，而是通过 MCP 协议发现工具、调用工具。

---

## 15. 事件防重 Key 设计

### 15.1 为什么要分这么多 key

这些 key 解决的是不同层级的问题，不能混成一个字段：

| Key | 谁生成 | 是否入库 | 什么时候用 | 是否强防重 |
|---|---|---|---|---|
| `request_id` | 外部 Agent / Demo 应生成 | 是 | 同一次外部请求重试 | 是 |
| `turn_id` | 外部 Agent / Demo 应生成 | 是 | 一轮 user -> recall -> assistant | 参与默认 dedupe |
| `run_id` | 外部 Agent / Demo 应生成 | 是 | 一次 Agent 执行链路 | 否，主要审计 |
| `event_id` | 外部 Agent / Demo 应为每条事件生成 | 是 | 单条 L0 事件重放 | 是，最高优先级 |
| `dedupe_key` | 外部 Agent / Demo 应为每类事件生成 | 是 | 同一 turn 内同类事件 | 是 |
| `content_hash` | memo 生成 | 是 | 内容指纹、摘要/向量一致性 | 否 |
| `context_key` | MCP Server 生成 | 否 | MCP before/after 找回临时上下文 | 否 |

实际所有权要分清：`request_id / turn_id / run_id / event_id / dedupe_key` 是 Agent 的业务关联信息；memo 只接收、透传并用于幂等。为了兼容旧调用方，未传时 memo 仍会生成兜底值，并在 MCP 返回中用 `key_sources` 标明它来自 `external_agent` 还是 `memo_compatibility_default`。`context_key` 则完全属于 MCP Server 的临时运行时状态，外部 Agent 不能自造。

### 15.2 防重优先级

L0 写入按固定顺序查重：

1. 先查 `event_id`，这是单条事件的强幂等。
2. 再查 `request_id + user_id + session_id + event_type`，这是外部请求级幂等。
3. 再查 `user_id + session_id + turn_id + event_type + dedupe_key`，这是同一轮同类事件防重。
4. `content_hash` 只做诊断，不自动阻止写入。

为什么 `content_hash` 不防重：用户可能连续两次发送完全一样的话，这在业务上应该是两轮新对话。如果只按内容 hash 去重，会误杀真实输入。

### 15.3 Demo 重试和用户重复发送的区别

| 场景 | 应该复用什么 | 结果 |
|---|---|---|
| 同一次 UI 提交网络重试 | 复用整组业务 key：`request_id/turn_id/run_id` 与对应 `event_id/dedupe_key` | 只写一条 user_message |
| MCP after_turn 写入失败后重试 | 复用 `context_key`，可传 assistant 的 `request_id/event_id/dedupe_key` | 只写一条 assistant_message |
| 用户主动又发了一遍同样文本 | 生成新的整组业务 key | 写成新的一轮 |

### 15.4 面试表达

> 我把防重分成事件级、请求级和 turn 内事件级三层。`event_id` 处理单条事件重放；`request_id` 处理外部同一次请求重试；`turn_id + event_type + dedupe_key` 处理同一轮里用户消息、助手消息、工具调用等重复 capture。`content_hash` 不参与自动防重，因为相同文本不一定是重复请求。

---

## 16. 数据库与向量库

### 16.1 MySQL 作为事实源

memo 的核心数据在关系数据库里，尤其是：

| 层 | 表 |
|---|---|
| L0 | `memory_events`、`conversations`、`event_chunks`、`attachments` |
| L1 | `memories` |
| L2 | `scenarios`、`scenario_operations` |
| L3 | `personas` |
| Pipeline | `memo_pipeline_states`、`memo_tasks` |

### 16.2 Milvus / 向量索引作为增强

[向量构建](app/memo/vector_index.py)以同批 HTTP 客户端依次请求。`memo.settings.EMBEDDING_BATCH_SIZE` 默认为 1，服务支持数组和逐条 index 时可设到 128。批响应缺项、编号冲突、模型或向量维度变化会在写入两个索引前失败。SQL 事件和分块有自己的事务，不能把索引失败解释成原文已回滚。见[分块与向量化](../../docs/模块文档/配置与记忆/Memo向量化与分块复测.md)。

向量库用于语义召回和相似去重，但不应该成为唯一事实源。

面试里可以强调：

> 向量库保存的是检索索引，不是最终事实。真正展示给用户或注入给模型的内容，会通过 SQL 再查一次源记录，避免向量索引里的副本和数据库不一致。

### 16.3 为什么需要 SQL fallback

实际工程里外部服务可能不可用。memo 的召回和去重保留 SQL fallback，意味着：

1. 向量库挂了，系统不至于完全不可用。
2. 单元测试不必强依赖 Milvus。
3. 小规模本地 Demo 可以更容易跑起来。

### 本模块延伸面试题与参考答案

#### Q1：为什么向量库不适合当唯一事实源？

A：向量库本质上是检索索引，不是业务事实源。它里面的 payload 可能过期、缺字段，或者和 SQL 数据不一致。如果直接把向量库返回内容当最终事实注入模型，可能会展示旧记忆或错误内容。

所以 memo 的做法是：向量检索返回候选 ID，再通过 SQL requery 获取真实内容。MySQL 保存事实，Milvus/向量索引负责加速语义召回。

#### Q2：MySQL 和 Milvus 数据不一致怎么办？

A：以 MySQL 为准。向量索引不一致时，可以通过 embedding_status、reindex task 或后台 reconcile 重新写入索引。召回阶段也尽量通过 ID 回查 SQL，避免直接信任向量 payload。

#### Q3：如何重建向量索引？

A：通过 reindex_vectors 这类后台任务扫描需要重建的 event chunk、memory、scenario、persona，重新生成 embedding 并写入向量库。这个能力风险和成本都比较高，所以应该作为管理员操作，不暴露给普通 MCP Agent。

#### Q4：SQL fallback 的召回质量会下降在哪里？

A：SQL fallback 主要依赖关键词、LIKE 或轻量 BM25，语义泛化能力比向量弱。比如“写作偏好”和“回答风格”没有共享关键词时，SQL 可能漏掉。但 fallback 能保证外部索引不可用时系统不完全瘫痪。

#### Q5：如果数据量变大，哪些查询最先需要优化？

A：最先需要优化的是按 user/session/time 的事件查询、memory search、chunk search、pipeline 扫描和 task 拉取。可以加组合索引、分页、时间窗口、批量处理、冷热数据分层，以及更严格的向量索引健康检查。

#### Q6：数据库与向量索引的最大难点和解决方案是什么？

A：最大难点是保持“事实源”和“检索索引”的边界。解决方案是 MySQL 保存真实状态，向量库只保存可重建索引；召回时用向量拿候选，再回查 SQL；外部索引失败时走关键词/SQL fallback。

---

## 17. Ops 与 Drill-down

### 17.1 Ops 的定位

Ops 不是给普通模型随便调用的“管理后台”，而是给开发者、Demo 或受控 Agent 用来观察和维护记忆系统的工具集。

当前包括：

| 能力 | 作用 |
|---|---|
| memory search | 搜索 L1 记忆 |
| conversation search | 搜索历史对话 |
| recall trace | 查看召回路径 |
| drill-down memory | 查看 memory 来源 |
| scenario review | 场景审计和操作 |
| rollback/retry/reindex | 管理员维护能力 |

### 17.2 为什么 MCP 首版不暴露管理员工具

普通 Agent 如果能调用 cleanup、rollback、reindex、persona review 等工具，风险很高：

1. 可能删除或污染用户记忆。
2. 可能跨用户访问。
3. 可能触发昂贵后台任务。
4. 可能影响审计链路。

所以首版 MCP 只暴露安全闭环需要的五个工具，管理员能力留在 Ops/CLI 内部。

### 17.3 Drill-down 的价值

当 Agent 说“我记得你喜欢中文解释”时，用户可能会问“你为什么这么认为”。Drill-down 可以让系统追溯：

1. 这条 L1 memory 的来源事件。
2. 来源对话原文或摘要。
3. 是否关联某个 L2 场景。
4. 是否影响过某次 recall。

这就是可解释记忆，而不是黑盒记忆。

---

## 18. 安全边界

### 18.1 当前首版假设

当前 MCP 版本适合：

1. 同机运行。
2. 可信 Agent 调用。
3. 调用方显式传入 `user_id` 和 `session_id`。
4. 本地 Demo 和开发验证。

### 18.2 远程版本需要补什么

如果未来把 MCP 暴露给远程 Agent，需要补：

| 能力 | 原因 |
|---|---|
| 鉴权 | 确认调用方身份 |
| user_id 绑定 | 防止 Agent 自己传别人的 user_id |
| HTTPS | 保护传输 |
| Origin 校验 | 防止浏览器侧滥用 |
| rate limit | 防刷、防成本爆炸 |
| tool 权限表 | 不同 Agent 能调用不同工具 |
| 审计日志 | 记录谁在什么时候访问了什么记忆 |
| 数据删除接口 | 满足用户隐私和纠错 |

### 18.3 面试表达

> 当前 MCP 是同机可信 Agent 版本，所以 user_id 由调用方传入。这个边界我会明确说明。远程化之后，user_id 不能再信任 client 参数，而应该从认证身份绑定，并且加权限、限流、审计和传输安全。

---

## 19. 和普通 RAG 项目的区别

| 对比点 | 普通 RAG | memo |
|---|---|---|
| 数据来源 | 文档或聊天切块 | Agent 运行事件 |
| 事实源 | 常常是向量库或文档库 | MySQL 事件层 |
| 抽象层级 | chunk 为主 | L0/L1/L2/L3 |
| 召回策略 | top-k 相似度 | 路由 + 分层 + 混合检索 + RRF |
| 可解释性 | 看命中 chunk | memory_injection + trace + drill-down |
| 更新方式 | 文档重建索引 | 后台 pipeline 渐进沉淀 |
| Agent 接入 | 项目内调用 | HostAdapter / LangGraph / MCP |

### 面试表达

> 如果说 RAG 是“让模型查资料”，memo 更像是“让 Agent 拥有可演化的工作记忆”。它当然也用 embedding 和检索，但重点不是文档问答，而是围绕用户和任务持续沉淀可追溯、可更新、可召回的多层记忆。

---

## 20. 项目亮点

### 20.1 工程亮点

1. 事件优先，原始事实可追溯。
2. L1/L2/L3 分层，避免所有信息混在一个向量空间。
3. Recall 支持问题路由，不同问题召回不同层。
4. 向量 + 关键词混合召回，通过 RRF 融合。
5. model_input 有预算控制，避免上下文膨胀。
6. memory_injection 和 recall trace 支持白盒调试。
7. 后台 pipeline 降低在线延迟。
8. MCP Server 让其他 Agent 可以标准协议接入。

### 20.2 面试里值得重点讲的点

最建议你重点讲这四块：

1. L0 event-first 为什么比直接写 memory 更稳。
2. L1/L2/L3 如何从事实、场景到 persona 逐层抽象。
3. Recall 如何按问题类型做分层召回。
4. MCP 如何把 memo 从项目内部能力变成外部 Agent 可用的服务。

---

## 21. 项目限制与改进路线

### 21.1 当前限制

| 限制 | 说明 |
|---|---|
| MCP context_key 在进程内 | 多进程/多实例需要外部状态存储 |
| 远程权限未完整实现 | 当前适合同机可信调用 |
| LLM 提取质量依赖 prompt 和模型 | 需要持续评估和人工 review |
| 向量召回质量依赖 embedding | embedding 模型更换需要 reindex |
| Demo 不是生产 UI | 主要用于验证和观测 |

### 21.2 后续路线

| 方向 | 可以怎么做 |
|---|---|
| 权限 | 引入 Agent token、user_id 绑定、tool allowlist |
| 分布式 MCP | context_key 外置 Redis/DB |
| 记忆治理 | 用户可查看、编辑、删除记忆 |
| 评估体系 | 构造 recall benchmark 和 extraction benchmark |
| 召回优化 | 引入 learning-to-rank 或更细路由 |
| 场景管理 | 场景 archive、merge review、冲突检测 |
| Persona review | 高 drift 时进入人工审核 |

---

## 22. 30 秒项目介绍模板

> 我做的 memo 是一个面向 Agent 的长期记忆系统。它不是简单把聊天记录塞进向量库，而是先用 L0 事件层保存所有用户消息、助手回答和工具调用，再异步提取 L1 长期记忆，聚合成 L2 场景，最后生成 L3 用户画像。每轮模型调用前，系统会根据问题类型做分层召回，把 persona、场景、长期记忆和原文证据组装成 model_input。为了让其他 Agent 使用，我还把它封装成 MCP Server，提供前后处理、搜索、下钻、图来源与冲突查询七个工具，通过 Streamable HTTP 做真实协议验证。

---

## 23. 2 分钟项目介绍模板

> 这个项目的目标是给 Agent 做一个可追溯、可演化的记忆系统。传统做法通常是把聊天记录切块后放进向量库，但这样会有几个问题：原始证据不稳定、长期偏好和短期对话混在一起、召回结果不可解释、外部 Agent 也不好接入。
>
> 我的设计从 L0 事件层开始。所有用户消息、助手回答、工具调用、工具结果和错误都会先作为 MemoryEvent 落库，conversations 只是投影视图。这样后续提取错了也可以重跑。
>
> 在 L0 之上，我做了三层记忆抽象。L1 是长期记忆，提取 preference、fact、constraint、goal，并保留 source refs。L2 是 scenario，把多个 L1 记忆聚合成项目或任务场景，解决记忆碎片化问题。L3 是 persona，从高价值场景里总结用户长期协作风格，并做版本化和 drift 检测。
>
> 召回时，系统会先判断当前问题是 persona、scenario、fact 还是 evidence 类型，再分别召回 L3/L2/L1/summary/raw chunk。底层使用向量和关键词混合检索，通过 RRF 做候选融合，并按上下文预算组装 model_input。每次注入都会写 memory_injection 事件，方便后续解释模型为什么看到这些记忆。
>
> 工程接入上，我做了 HostAdapter 和 LangGraph Demo。内部 MCP 通过 Streamable HTTP 提供七个工具，其中五项覆盖对话前后处理、两种搜索和证据下钻，另外两项查图来源与冲突。这样其他 Agent 不需要 import 项目内部 Python 代码，也能用标准协议接入 memo。

---

## 24. 高频面试问答

### Q1：你的项目和普通 RAG 有什么区别？

A：普通 RAG 主要面向文档问答，核心是 chunk 检索。memo 面向 Agent 记忆，核心是事件溯源和多层抽象。它先保存 L0 原始事件，再提取 L1 长期记忆，聚合 L2 场景，生成 L3 persona。召回时也不是统一 top-k，而是按问题类型召回不同层级。

### Q2：为什么要做 L0？

A：L0 是事实源。没有 L0，后续记忆提取错了就很难恢复，也没法解释一条记忆来自哪段原始对话。L0 保存完整事件后，L1/L2/L3 都可以看作派生视图，可以重跑、审计和回滚。

### Q3：L1/L2/L3 分别是什么？

A：L1 是结构化长期记忆，比如偏好、事实、约束和目标。L2 是场景，把多个 L1 聚合成项目或任务背景。L3 是 persona，从场景中总结用户长期协作风格。

### Q4：为什么需要 L2？

A：单条 L1 太碎。用户做一个项目时，会分多轮说需求、约束、方案和修改意见。L2 把这些碎片聚合成场景，让 Agent 后续能快速恢复“这个项目是什么、当前约束是什么、用户想怎么做”。

### Q5：Persona 有什么风险？

A：Persona 是高层抽象，如果错了会长期影响回答。所以项目里做了版本化和 drift 检测，后续还可以加用户 review、删除和纠错能力。

### Q6：召回为什么要分路由？

A：不同问题需要不同证据。问“我喜欢什么风格”要召回 persona 和 preference；问“刚才原话是什么”要召回 raw chunk。统一 top-k 容易把不相关层级混在一起。

### Q7：为什么用混合检索？

A：向量适合语义相似，但可能错过精确关键词；关键词适合精确匹配，但不懂语义。混合后用 RRF 融合，可以兼顾两者，而且不需要强行统一分数尺度。

### Q8：如何保证模型输入不会太长？

A：召回结果会按层预算组装。persona、scenario、memory、summary、raw chunk 都有预算比例，并且会丢弃高层已经覆盖的重复 L1，避免上下文膨胀。

### Q9：MCP Server 做了什么？

A：内部 MCP 沿用 HostAdapter、MemoService 和 Ops 实现。前后处理、两种搜索、证据下钻是五个基本工具，另有图来源及冲突查询。

### Q10：为什么同行只看到一个工具？

A：同行连接的是独立受限服务。它验证身份与授权会话，仅提供 `memo_memory_search`，不接受把读取委托变成写入、下钻或后台管理的请求。

### Q11：context_key 是什么？

A：它是 MCP before_turn 和 after_turn 之间的上下文句柄。before_turn 会创建 HostTurnContext，Server 用 context_key 保存它；after_turn 再用这个 key 找回上下文，完成助手消息写入和 turn 收尾。

### Q12：stdio 和 Streamable HTTP 有什么区别？

A：stdio 是 client 启动 server 子进程，通过 stdin/stdout 通信；Streamable HTTP 是 server 独立运行，client 通过 HTTP endpoint 调用。当前 Demo 更适合 Streamable HTTP，因为它便于单独启动服务、观察连接和给多个本机 client 共用。

### Q13：怎么确认 Demo 真的走 MCP？

A：看 Demo 右侧的 MCP 工具调用记录、transport 字段，以及关闭 MCP Server 后是否报连接错误。如果关闭服务后还能正常调用，那就说明还有 direct fallback，需要检查 Demo 路径。

### Q14：如果远程部署 MCP，最大风险是什么？

A：最大风险是用户身份和权限。远程版本不能相信 client 传入的 user_id，必须从认证身份绑定用户，并做 tool allowlist、审计、限流和传输加密。

### Q15：后台任务失败怎么办？

A：失败会记录到任务状态和 pipeline 状态里。因为 L0 原始事件已经落库，所以可以重试 summary、embedding、L1/L2/L3，不会丢掉原始事实。

### Q16：向量库挂了系统还能用吗？

A：核心写入还能用，召回和去重会降级到 SQL/关键词路径，质量会下降但不应完全不可用。向量库在这个项目里是检索增强，不是唯一事实源。

### Q17：怎么评估这个系统？

A：可以分四类评估：capture 是否完整落库；extraction 是否提取出正确 L1；recall 是否命中应该命中的记忆；end-to-end 是否让模型回答更符合用户偏好和项目背景。

### Q18：如果一条错误记忆影响了回答，怎么定位？

A：先看本轮 `memory_injection`，确认模型看到了哪些 memory/scenario/raw chunk；再用 recall trace 查看候选和融合过程；最后 drill-down 到 memory 来源事件，判断错误来自原文、提取还是召回。

### Q19：这个项目最难的工程点是什么？

A：不是单点 embedding，而是保持在线回答延迟、后台记忆更新、召回可解释性和外部协议接入之间的一致性。尤其是 before/after 生命周期、任务重试和 recall trace，需要设计清楚。

### Q20：你会怎么继续优化？

A：我会优先做三件事：第一是补远程 MCP 鉴权和 user_id 绑定；第二是做 recall/extraction 评估集；第三是增加用户可编辑记忆的治理界面，让错误记忆能被用户发现和修正。

---

## 25. 可追问清单

### 架构类

1. 为什么选择 L0/L1/L2/L3 分层？
2. 分层会不会让系统过重？
3. 如果只做 L1，不做 L2/L3，会损失什么？
4. 如何保证场景和 persona 不会越来越泛化？
5. 这个系统更像 RAG、memory system 还是 agent platform？

### 数据类

1. memory_events 和 conversations 为什么分开？
2. source refs 怎么设计？
3. event chunk 和 summary chunk 有什么区别？
4. 向量索引里的内容和 SQL 内容不一致怎么办？
5. 用户删除数据时要删哪些层？

### 算法类

1. 路由是规则还是模型？
2. 为什么 RRF_K 取固定值？
3. session bonus 是为了解决什么问题？
4. 如何判断召回质量？
5. 如何减少错误召回？

### 工程类

1. 后台任务如何做到幂等？
2. after_turn 失败会不会丢消息？
3. 多 Agent 同时调用同一个用户记忆会怎样？
4. context_key 放内存有什么限制？
5. Streamlit Demo 和真实生产环境差在哪里？

### MCP 类

1. MCP 工具参数为什么需要 user_id/session_id？
2. 为什么不把所有 Ops 都暴露出去？
3. Streamable HTTP 相比 stdio 的部署优势是什么？
4. 如何给不同 Agent 配不同权限？
5. MCP resources/prompts 未来可以怎么加？

---

## 26. 启动命令速查

在仓库根目录按[配置入口](../../config/README.md)安装依赖，核对 Nacos 引导后启动内部服务：

```sh
.venv/bin/python tools/devctl check --services memo
.venv/bin/python tools/devctl start --services memo
```

[Demo](demo/README.md) 和[会员只读服务](README.md#同行-agent-私人查询)按需启动。测试从 `ai/memo/` 执行：

```sh
../../.venv/bin/python -m pytest -q tests/test_member_mcp.py tests/test_mcp_server.py tests/test_memo_tools.py
../../.venv/bin/python -m pytest -q -rs
```

---

## 27. 源码证据索引

| 想证明的点 | 看哪里 |
|---|---|
| L0 事件写入 | `app/memo/kernel.py` |
| MemoryEvent 字段 | `app/db/models/memory_event.py` |
| conversations 是投影视图 | `app/memo/kernel.py`、`app/db/models/conversation.py` |
| L1 提取 | `app/memo/extract.py` |
| L2 场景 | `app/memo/scenario.py`、`app/db/models/scenario.py` |
| L3 persona | `app/memo/persona.py`、`app/db/models/persona.py` |
| recall 路由和融合 | `app/memo/recall.py` |
| recall trace | `app/memo/recall_trace.py` |
| pipeline 状态 | `app/memo/pipeline.py`、`app/db/models/pipeline_state.py` |
| 后台任务 | `app/workers/tasks.py`、`app/workers/worker.py` |
| HostAdapter | `app/adapters/host_adapter.py` |
| LangGraph 接入 | `app/adapters/langgraph.py` |
| MCP Server | `app/adapters/mcp_server.py` |
| Demo MCP Client | `demo/mcp_client.py` |
| Streamlit Demo | `demo/streamlit_app.py` |
| 外部 Agent 示例 | `examples/external_langgraph_agent.py` |
| MCP 测试 | `tests/test_mcp_server.py` |

---

## 28. 面试前复习 checklist

| 检查项 | 是否掌握 |
|---|---|
| 能用 30 秒讲清 memo 是什么 |  |
| 能画出 L0/L1/L2/L3 架构图 |  |
| 能解释为什么 L0 是事实源 |  |
| 能区分 raw chunk、summary、L1 memory |  |
| 能讲清 L2 scenario 的意义 |  |
| 能讲清 L3 persona 的风险和版本化 |  |
| 能解释 recall 四种路由 |  |
| 能解释向量 + 关键词 + RRF |  |
| 能解释 memory_injection 和 trace |  |
| 能讲清后台 pipeline 为什么异步 |  |
| 能说明 HostAdapter before/after 生命周期 |  |
| 能区分内部 MCP 的七个工具和会员只读端的一个工具 |  |
| 能解释 Streamable HTTP 和 stdio 区别 |  |
| 能说出当前限制和改进方向 |  |
| 能现场启动 MCP Server 和 Demo |  |

---

## 29. 最推荐的答辩主线

如果时间有限，建议按这条线讲：

1. 先说目标：给 Agent 做长期记忆，不是普通文档 RAG。
2. 再说底座：L0 event-first，保证事实源和可追溯。
3. 再说抽象：L1 记忆、L2 场景、L3 persona。
4. 再说召回：按问题路由，分层召回，混合检索，RRF 融合。
5. 再说工程：后台 pipeline 降低延迟，trace 支持 debug。
6. 最后说接入：HostAdapter 给内部 Agent，MCP 给外部 Agent，Streamable HTTP 做协议验证。

这条主线的好处是，它不是堆技术名词，而是在回答一个清晰问题：

> Agent 怎样可靠地记住用户、项目和证据，并且让别的 Agent 也能安全使用这些记忆？

---

## 30. 各模块难点与解决方案（面试重点版）

这一节专门回答“你做这个模块时难点在哪里、你怎么解决的”。面试官通常不是只想听功能列表，而是想看你是否理解工程取舍。

---

### 30.1 L0 事件层

#### 模块目标

L0 的目标是保存 Agent 运行过程中的完整事实，包括用户消息、助手消息、工具调用、工具结果、错误、附件和记忆注入记录。它不判断什么是长期记忆，只保证原始证据可靠、可追踪、可重放。

#### 难点 1：不能把“聊天展示”和“事实源”混在一起

如果只用 conversations 保存聊天记录，短期看实现简单，但长期会遇到问题：工具调用、错误、附件、父子事件、run_id、turn_id 等信息难以表达；后续 L1/L2/L3 提取也缺少稳定来源。

解决方案是把 `memory_events` 作为事实源，`conversations` 只是从事件投影出来的展示视图。这样 UI 要展示聊天时读 conversations，记忆系统要追溯证据时读 memory_events。

面试回答可以这样说：

> 我把 L0 设计成 event-first，而不是 chat-first。聊天记录只是事件的一种投影视图，真正的事实源是 MemoryEvent。这样后续提取、召回、审计、重跑都能回到同一份原始证据。

#### 难点 2：写入必须尽量幂等

Agent 调用常常会重试。比如页面重复提交、网络超时后重发、后台任务重新执行，都可能造成同一条消息重复落库。重复事件会继续污染 L1 提取和 recall。

解决方案是引入 `request_id`、`dedupe_key`、`content_hash` 等字段，结合数据库唯一约束和业务检查，尽量保证同一请求不会被重复写成多条事实。

#### 难点 3：附件和多模态内容不能阻塞主链路

附件可能需要 OCR、解析、摘要、向量化。如果在用户消息写入时同步完成，回答延迟会很高。

解决方案是 L0 只保存附件元数据和关联关系，文件内容、OCR、chunk、summary、embedding 走后续派生任务。这样“先落事实，再做语义加工”，主链路更稳。

#### 当前不足

当前 L0 已经有较完整的事件结构，但生产化还需要更严格的数据治理能力，比如用户删除、敏感信息识别、跨租户隔离和更完善的审计查询。

---

### 30.2 L1 记忆提取

#### 模块目标

L1 的目标是从原始事件中提取长期有价值的结构化记忆，包括 preference、fact、constraint、goal。它要比原始聊天更抽象，但又不能过度脑补。

#### 难点 1：LLM 容易把临时信息误提成长期记忆

用户一句“今天先简单说”可能只是当前任务要求，不一定代表长期偏好。如果直接让 LLM 提取并写库，会导致长期记忆污染。

解决方案是把 LLM 输出视为候选，而不是最终真理。候选要经过长期价值过滤、类型校验、source refs 绑定和去重，再进入 memory 表。

面试回答可以这样说：

> L1 的难点不是生成一句总结，而是判断它值不值得长期保存。我把 LLM 放在候选生成位置，后面再做质量过滤和来源绑定，避免把短期上下文写成长期人格。

#### 难点 2：重复记忆会被召回放大

如果用户多次表达类似偏好，比如“详细点”“展开说”“给我完整答案”，系统可能写出多条重复 preference。召回时这些重复项会互相强化，让模型误以为这是更多不同证据。

解决方案是先用向量相似度找近似已有记忆，再用 SQL fallback 做基础匹配，尽量合并或更新已有记忆，而不是无限新增。

#### 难点 3：记忆需要可解释来源

长期记忆如果没有来源，就很难回答“你为什么这么认为”。用户一旦质疑，系统只能给模糊解释。

解决方案是每条 L1 绑定 source refs，后续 `memo_drill_down_memory` 可以下钻到原始事件、摘要或 chunk。

#### 当前不足

L1 的提取质量仍依赖 prompt、模型和评估集。后续需要构造 extraction benchmark，例如给定一批对话，标注哪些应该进入 L1、类型是什么、哪些不应该进入。

---

### 30.3 L2 场景记忆

#### 模块目标

L2 的目标是把多条 L1 记忆组织成项目、任务或长期主题场景，解决“长期记忆碎片化”的问题。

#### 难点 1：场景边界很难判断

用户可能在同一会话里讨论多个项目，也可能跨多个会话持续讨论同一个项目。只按 session 切分会不准，只按语义相似也可能把两个同名技术主题误合并。

解决方案是综合使用 source_memory_ids、标题摘要语义、session 关联、时间线、heat、evidence_count 等信号。场景支持 create/update/merge，而不是简单 append。

面试回答可以这样说：

> L2 最难的是场景边界。它不是纯聚类问题，因为项目会跨会话延续，也会在一个会话里混杂。我的做法是让场景成为可更新实体，通过来源记忆、热度、证据数和语义相关性共同维护。

#### 难点 2：误合并会污染后续召回

两个场景一旦错误 merge，后续模型会拿到混合背景。比如两个项目都提到 MCP，但约束不同，错误合并会直接影响回答。

解决方案是保留 `scenario_operations` 或类似审计能力，记录 create/update/merge 的来源，并支持后续 review/rollback。文件投影也方便人工检查场景是否合理。

#### 难点 3：场景摘要不能丢掉关键约束

L2 会把多条 L1 压缩成 summary，如果压缩时丢掉“不做远程 HTTP”“不暴露管理员工具”这类约束，后续召回就可能误导模型。

解决方案是把 constraint 类 L1 作为场景摘要里的高优先级信息，同时保留 source_memory_ids，必要时 drill-down 回原始证据。

#### 当前不足

当前 L2 已经具备场景生成、更新、合并和投影基础，但更高级的场景冲突检测、人工审核 UI、跨项目 namespace 还可以继续增强。

---

### 30.4 L3 Persona

#### 模块目标

L3 的目标是从长期场景中总结用户稳定画像，例如表达偏好、协作习惯、回答风格和长期工作方式。

#### 难点 1：Persona 很容易过度推断

从几次对话就推断用户人格，风险很高。比如用户临时要求“详细介绍 MCP”，不能马上推断用户永远喜欢长篇解释。

解决方案是 L3 主要从高 evidence 的 L2 场景中生成，而不是直接吃所有 L1。没有足够 L2 时可以 fallback 到高价值 L1，但要降低确信度。

面试回答可以这样说：

> Persona 是高影响记忆，我不会让它每轮被短期输入改写。它主要从稳定场景里刷新，并做版本化和 drift 检测，避免一次对话污染长期画像。

#### 难点 2：用户偏好会变化

长期画像不是永久真理。用户可能一开始喜欢详细解释，后来要求只给结论。

解决方案是 persona 版本化。每次刷新生成新版本，比较新旧相似度、长度变化和片段 diff。如果变化过大，可以标记为高 drift，后续进入 review 或人工确认。

#### 难点 3：Persona 会影响很多回答

错误 L1 只影响被召回时的回答，错误 persona 可能几乎每轮都影响回答风格。因此 persona 的写入门槛应该比普通 memory 更高。

解决方案是控制刷新频率、依赖高质量场景、记录 source_scenario_ids，并在召回预算里限制 persona 占比。

#### 当前不足

当前 persona 已有版本化和 drift 检测思路，但生产化还需要用户可见的 persona review 页面，以及更明确的敏感信息过滤。

---

### 30.5 Recall 召回引擎

#### 模块目标

Recall 的目标是在每轮模型调用前，把最相关的长期记忆、场景、persona 和原文证据组装成 `model_input`。

#### 难点 1：不同问题需要不同记忆层

用户问“我喜欢什么风格”和“刚才原话是什么”，需要的上下文完全不同。前者需要 persona/preference，后者需要 raw chunk/evidence。

解决方案是先做 route：persona_query、scenario_query、fact_query、evidence_query。不同 route 使用不同层级预算和 top-k。

面试回答可以这样说：

> Recall 不是简单 top-k。我先判断用户问题是在问偏好、场景、事实还是证据，再按层召回 L3/L2/L1/summary/raw。这样模型拿到的上下文和问题意图更匹配。

#### 难点 2：向量检索和关键词检索分数不可比

向量相似度、BM25 或 LIKE 得分不在同一尺度，直接相加容易失真。

解决方案是使用 RRF 按排名融合。RRF 不要求不同检索器分数可比，只看候选在各通道中的名次，适合混合召回。

#### 难点 3：上下文预算有限

记忆系统越用越久，候选越多。如果把所有相关内容都塞给模型，会浪费上下文，甚至让模型被旧信息干扰。

解决方案是设置分层预算：persona、scenario、memory、summary、raw_chunk、task_context 各占一定比例；同时去掉高层已经覆盖的低层重复项，并记录 dropped IDs。

#### 难点 4：召回错误需要能定位

如果模型回答错了，问题可能来自原文、summary、L1、L2、L3、route、融合排序或预算裁剪。没有 trace 很难定位。

解决方案是保存 recall trace 和 `memory_injection` 事件，记录 route、候选、融合、注入内容、丢弃项和质量信息。

#### 当前不足

当前 route 主要是规则驱动，解释性好，但复杂表达下可能不够灵活。后续可以基于评估集引入模型路由或学习排序。

---

### 30.6 Pipeline 与后台任务

#### 模块目标

Pipeline 的目标是在不拖慢在线回答的前提下，逐步完成摘要、embedding、L1 提取、L2 场景和 L3 persona 刷新。

#### 难点 1：在线链路和后台链路边界要清楚

如果所有记忆处理都同步做，用户会等很久；如果全异步，当前轮又可能没有必要上下文。

解决方案是当前轮必须的 capture 和 recall 同步完成；长期沉淀任务异步执行。这样在线体验可控，长期记忆最终一致。

面试回答可以这样说：

> 我把“回答当前问题需要的”和“长期沉淀需要的”分开。用户消息落库和 recall 是同步的，summary、embedding、L1/L2/L3 走后台任务，靠 pipeline state 和 task 状态恢复。

#### 难点 2：后台任务可能失败或重复

模型服务、向量库、数据库都可能失败；任务队列也可能重复投递。

解决方案是任务记录状态，pipeline state 记录 cursor 和 failed stage；具体写入尽量幂等，通过 ID、唯一键、状态检查和去重避免重复结果。

#### 难点 3：多层流水线有依赖关系

L2 依赖 L1，L3 依赖 L2。如果依赖没准备好就跑，结果会差；如果等太久，又不够及时。

解决方案是配置阈值和时间间隔，例如 warmup turns、L2 memory threshold、persona scenario threshold、idle/reconcile 扫描等。它不是每轮强刷，而是渐进推进。

#### 当前不足

后续可以加强任务优先级、死信队列、批量处理、分布式 worker 和更可视化的 pipeline 监控。

---

### 30.7 HostAdapter 与 Agent 生命周期

#### 模块目标

HostAdapter 的目标是让不同 Agent 框架以统一方式接入 memo，不需要直接操作底层 service。

#### 难点 1：必须把一轮对话串起来

一次 Agent 调用里有用户输入、召回上下文、模型输出、工具调用和错误。它们必须共享 turn_id/run_id，否则后续审计时无法还原。

解决方案是 `before_model_call` 创建 HostTurnContext，`after_model_call` 使用同一个 context 完成助手输出捕获，工具和错误 hook 也挂到同一轮。

#### 难点 2：不能强绑定某一个 Agent 框架

如果只服务 Streamlit Demo 或只服务 LangGraph，其他 Agent 很难复用。

解决方案是把核心接入放在 HostAdapter，LangGraph adapter 和 MCP Server 都只是外层包装。这样换 Agent 框架时，核心记忆逻辑不用重写。

#### 当前不足

不同 Agent 框架对 tool call、streaming output、error handling 的表达不一样，后续可以补更标准的 event mapping 和 streaming capture。

---

### 30.8 MCP Server

#### 模块目标

MCP Server 的目标是让其他 Agent 通过标准协议使用 memo 的记忆能力，而不是直接 import 项目内部 Python 模块。

#### 难点 1：协议适配不能污染业务逻辑

如果 MCP Server 里重新实现 capture、recall、search，后续会出现两套逻辑。

内部服务使用 `MemoHostAdapter` 和 `MemoOpsService`，图来源查询另走 Neo4j 存储。会员受限查询独立注册，不能从工具名称推断授权等价。

面试回答可以这样说：

> MCP 在这个项目里是边界层，不是业务层。我只在 MCP 里做参数映射、context_key 生命周期和错误返回，记忆写入和召回仍然复用 HostAdapter/MemoService。

#### 难点 2：before 和 after 跨两次协议调用

MCP 工具调用天然是一次一次的，但 memo 的一轮对话需要 before 和 after 共享 HostTurnContext。

解决方案是 server 进程内维护 `context_key -> HostTurnContext`。before 成功保存 key，after 成功删除 key，after 失败保留 key 便于重试。

#### 难点 3：Streamable HTTP 和 stdio 行为不同

stdio 要保证 stdout 只有协议消息；HTTP 要考虑 endpoint、多个 client、服务生命周期和错误响应。

解决方案是应用日志统一写 stderr，协议返回走 MCP SDK；当前 Demo 使用 Streamable HTTP，这样更容易启动独立 server 做真实协议验证。

#### 难点 4：远程化安全边界更复杂

当前本机可信 Agent 可以传 user_id，但远程 Agent 不能被信任。

解决方案是首版明确不做远程鉴权，只面向同机可信；后续远程版本必须加 auth、user_id 绑定、tool allowlist、rate limit、审计和 HTTPS。

#### 当前不足

context_key 目前在进程内，适合单进程。多实例部署需要 Redis/数据库保存上下文，或者把 HostTurnContext 改造成可序列化状态。

---

### 30.9 Demo 与可观测性

#### 模块目标

Demo 的目标不是生产 UI，而是让开发者和面试官能看见 memo 的工作过程。

#### 难点 1：用户很难判断“到底有没有走 MCP”

如果 Demo 表面上能聊天，但内部其实 direct 调用 Python service，协议验证就没有意义。

解决方案是 Demo 固定走 MCP Client，并在右侧观测区展示 MCP 工具名、参数、结果、耗时和协议错误。同时关闭 MCP Server 后，Demo 应该出现连接错误，作为反向验证。

#### 难点 2：记忆系统如果不可视，就很难 debug

模型回答不符合预期时，问题可能在写入、提取、召回、融合、预算或模型本身。没有观测区只能猜。

解决方案是展示 model_input、recall IDs、trace、工具调用、search/drill-down 结果和后台状态，让每一步都能被检查。

#### 当前不足

Demo 仍然主要服务开发验证，不是面向普通用户的记忆治理产品。未来可以把 memory review、delete、edit、scenario merge review 做成更完整 UI。

---

### 30.10 数据库与向量索引

#### 模块目标

MySQL 保存事实源和结构化状态，向量索引用于语义检索和相似去重。

#### 难点 1：向量库不能成为事实源

向量库里的 payload 可能过期、缺字段或和 SQL 不一致。如果直接把向量库返回内容注入模型，可能展示旧数据。

解决方案是向量检索只返回候选 ID，再通过 SQL requery 获取真实内容。这样 MySQL 仍是事实源，Milvus 是检索加速层。

#### 难点 2：外部索引不可用时不能全系统瘫痪

Milvus 或 embedding 服务可能不可用。如果系统完全依赖向量召回，Demo 和基础功能会一起失败。

解决方案是保留关键词 lane 和 SQL fallback。质量可能下降，但系统仍能提供基础搜索和召回。

#### 难点 3：索引重建要可控

embedding 模型变化或索引损坏时，需要 reindex。如果普通 Agent 可以随便触发，会造成资源浪费和数据风险。

解决方案是 reindex 留在 Ops/CLI 管理能力里，不作为普通 MCP 工具暴露。

---

### 30.11 测试体系

#### 模块目标

测试要证明的不只是函数能跑，而是协议、生命周期和主链路都符合预期。

#### 难点 1：直接调用 Python 函数不能证明 MCP 可用

如果测试绕过 MCP Client，无法发现协议初始化、工具发现、参数序列化、HTTP endpoint 等问题。

解决方案是协议测试启动真实 MCP Server，通过官方 Client 做 initialize、list_tools、call_tool。

#### 难点 2：记忆系统测试容易受环境影响

数据库、向量库、LLM、时间、后台任务都会让测试变不稳定。

解决方案是分层测试：单元测试验证参数和生命周期；协议测试验证 MCP；主链测试验证 before/search/drill-down/after；完整集成测试再覆盖真实环境。

#### 难点 3：Demo 一致性需要对照

如果 direct 和 MCP 两种模式共存，可能出现一边走新逻辑、一边走旧逻辑。

解决方案是用同一问题对比 direct/MCP 的 model_input、recall IDs 和落库结果。当前你要求 Demo 改成只用 MCP 后，验证重点变成“关闭 MCP Server 是否失败”和“观测区是否有真实 MCP 工具调用”。

---

## 31. 模块难点速查表

| 模块 | 最大难点 | 当前解决方案 | 后续优化 |
|---|---|---|---|
| L0 事件层 | 事实源和展示视图容易混淆 | `memory_events` 做事实源，`conversations` 做投影 | 数据治理、隐私删除、跨租户隔离 |
| L1 记忆 | LLM 容易过度提取和重复提取 | 候选过滤、source refs、向量去重、SQL fallback | extraction benchmark、冲突处理 |
| L2 场景 | 场景边界和误合并 | create/update/merge、source_memory_ids、heat/evidence | merge review、namespace/project_id |
| L3 Persona | 高层画像容易污染长期行为 | L2-primary、版本化、drift 检测 | 用户 review、敏感信息过滤 |
| Recall | 不同问题需要不同上下文 | route + 分层预算 + 混合检索 + RRF | 模型路由、学习排序、评估集 |
| Pipeline | 在线延迟和最终一致性平衡 | 同步 capture/recall，异步 L1/L2/L3 | 优先级队列、死信、分布式 worker |
| HostAdapter | 一轮对话要可追踪 | HostTurnContext 串 before/after/tool/error | streaming capture、更多框架适配 |
| MCP | 协议调用跨 before/after 状态 | context_key 映射 HostTurnContext | 外部状态存储、远程鉴权 |
| Demo | 很难证明真实链路 | 展示 MCP tool trace、参数、耗时、错误 | 记忆治理 UI、更多诊断面板 |
| 向量索引 | 索引不是事实源且可能不可用 | SQL requery、keyword fallback | reindex 管理、索引健康监控 |
