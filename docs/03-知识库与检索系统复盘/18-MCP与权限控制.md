# 18 · 一次 MCP 请求，权限在哪些地方生效

同一位成员既能查看同行规则，也可能是某个项目的开发者。普通行程建议没有理由读取整个代码仓库。把两类工具放在同一个服务里时，必须分别决定“身份能做什么、能对哪个资源做、结果返回前授权是否仍有效”。

## 从历史清单核对当前注册表

[早期实施记录](../模块文档/知识库/MCP实施记录.md)列了当时 13 个入口。当前应先看 [ToolService.registry](../../ai/knowledge-base/scripts/kb_mcp_transport.py)，再以当前身份的 `tools/list` 确认，已增加供同行调用方检查会员与空间绑定的 `kb_identity`。完整静态注册表有 14 项，绝不代表一个账号默认同时可用。

| 工具族 | 入口 | 实际作用 |
| --- | --- | --- |
| 会员绑定 | `kb_identity` | 用当前凭据返回受信会员与已授权空间，不接受自报会员号 |
| 文档 | `kb_ask`、`semantic_search` | 共享文档检索逻辑，参数分别为 question、query；后者名称不意味着使用向量数据库 |
| 状态 | `health`、`coverage`、`kb_status`、`kb_projects_list` | 服务、允许范围和可见资料信息，覆盖状态不能代替业务审核 |
| 本人数据 | `db_query` | 固定的本人乘车人、车票、订单查询模板；不是任意 SQL 控制台 |
| 源码 | `code_search`、`code_read`、`query_class`、`find_endpoints`、`find_source_endpoints`、`query_table` | 需要代码读取能力与目标项目授权，结果是静态资料 |

`db_query` 是 KB 工具集中受限的既有只读接口，详见[查询模板](../../ai/knowledge-base/scripts/kb_business_queries.py)。同行 Agent 的查票及购票仍走 Java 票务 MCP，KB 不能代替库存核验或订单写入。

## 两层授权与每次调用的检查

[AccessStore](../../ai/knowledge-base/scripts/kb_access.py) 用凭据识别主体，核对撤销、到期和账户启用状态；`revalidate` 还会检查主体修订号。不同角色的能力可以合并，但对象范围还要另外判断。例如 developer 有 `code.read`，仍需项目 read 或 manage 授权；只有 scheduler 角色和 refresh 范围的调度身份可发起刷新，不能拿来读取源码。

MCP 入口按 HTTP 请求建立身份，使用 `ContextVar` 保存本次身份，退出时恢复。列表会过滤工具，直调时 `ToolService.call` 仍会查真实注册表、验证能力和参数 Schema。声明 `additionalProperties=false` 拒绝额外身份字段。成功结果结构区分 `data`、`grounding` 与 `execution`，序列化后超过 1,536 KiB 要缩小请求。

[HTTP 中间件](../../ai/knowledge-base/scripts/kb_http_access.py)在认证和配额扣减之间复用连接，进入异步等待前释放。MCP 入口再次认证；[ToolService](../../ai/knowledge-base/scripts/kb_mcp_transport.py) 复用固定参数校验器和来源服务，调用时才核实能力、参数、项目权限。`code_read` 的路径即使不存在，返回前也要重验项目权限。连接复用只发生在同一次同步调用内，权限和查询结果不跨请求复用。

## 个人资料为什么不能只在最后删掉

假设 A 引用私人文档 B，C 又引用 A。即便最后删掉 B 的引文，扩展词也可能泄露 B。`SearchRelease` 在加载时建立反向依赖，`visible_documents` 从缺失或不可见的目标开始，沿 B → A → C 传播排除，每个被排除项最多加入一次待处理集合。最后再用本次身份的允许集合减掉它们。这样避免了每一层都扫描整个发布。参见[深链和环的对照](../模块文档/知识库/检索与可见性性能复测.md)。

查询再按允许集合约束初查、补查及提词统计。返回前复验身份、当前可见集合以及逐条文档权限；集合变动时应重试查询，不能继续使用撤权前的结果。`category` 只是选择可查范围中的子集，不能赋予权限。底层 `search_documents` 是内部函数，直接调用它的算法测试不能代替多用户权限验收。

## 同行 Agent 如何只取所需证据

```mermaid
sequenceDiagram
    participant A as 同行 KnowledgeClient
    participant K as KB MCP
    participant P as 授权与文档空间
    A->>K: kb_identity：仅发送空间
    K->>P: 校验会员绑定与空间权限
    K-->>A: 当前会员与空间
    alt 会员或空间不一致
        A->>A: 拒绝，不提交私人问题
    else 身份一致
        A->>K: kb_ask：问题和空间
        K->>P: 重验权限，按可见范围检索
        K->>P: 再次核验授权与引用对象
        K-->>A: 发布 ID、引用、证据锚点
        A->>A: 核对版本、范围、原文，保留未核实状态
    end
```

[KnowledgeClient.ask](../../ai/agents/travel/mcp_clients.py) 的工具允许集合只有 `kb_identity` 与 `kb_ask`。返回时核对原问题、授权空间、发布版本、锚点、证据 ID 不重复以及来源 ID 与文档版本一致。最终交给上层的是 `coverage=unverified`、发布 ID、带文档及版本标识的原文，不把工具返回的所有字段送给模型。

[隔离联调记录](../模块文档/同行Agent/同行记忆与规则证据隔离联调.md)使用临时资料和两位合成会员，记录了读取旧偏好、规则换版、越权拒绝和撤权。测试中旧偏好不覆盖本人新委托，读取资料没有改写同行任务状态。虚构接驳规则不能拿来当作真实铁路规则。

## 实验与验收答案

```bash
# 多用户、共享缓存、角色变更、同一工具的并发请求
.venv/bin/python -B -m unittest discover -s ai/knowledge-base/scripts -p 'test_mcp_access.py' -v
.venv/bin/python -B -m unittest discover -s ai/knowledge-base/scripts -p 'test_code_sources.py' -v

# 跨模块身份握手和撤权，临时文档加进程内协议传输
.venv/bin/python -B -m unittest discover -s ai/knowledge-base/scripts -p 'test_agent_mcp.py' -v
```

| 故障注入 | 预期结果 | 相关测试 |
| --- | --- | --- |
| 维护者先预热，普通用户再查同样问题 | 各自可见文档不同，不能返回对方私人内容 | [缓存与可见性](../../ai/knowledge-base/scripts/test_mcp_access.py) |
| 已见过某工具后被降级 | 直接调用仍拒绝，旧列表不再有效 | [角色变更](../../ai/knowledge-base/scripts/test_mcp_access.py) |
| Agent 预期会员与凭据绑定不同 | `kb_ask` 的审计调用数应为 0 | [跨会员拒绝](../../ai/knowledge-base/scripts/test_agent_mcp.py) |
| 身份核验成功后、正式查询前撤销 | 后续检索被拒绝，身份预检不是一次授权永久有效 | [中途撤权](../../ai/knowledge-base/scripts/test_agent_mcp.py) |

**综合自测：** 设计一场“某条规则刚刚更新，两个成员却看到不同结果”的排查。

**参考答案：** 先确认问题与空间、时间和实际发布 ID；确认编辑是否已检查发布，而非停在草稿。接着核对两人的绑定、文档可见性、跨文档引用依赖和分类过滤。最后对照各自可见范围下的初查、补查、排序和停止原因。不同权限造成的差异可能完全正确；只有同一发布、等价权限和相同参数仍出现不应有的差异时，才进一步排查缓存或并发。记录脱敏后的来源和检查结果即可，不要把甲的私人原文带给乙。

---

[上一章：证据定位与复核](17-证据定位与复核.md) · [本卷目录](README.md) · [全书目录](../README.md)
