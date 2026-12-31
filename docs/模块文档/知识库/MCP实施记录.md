# MCP 实施记录

日期：2026-12-22。本轮交付 P0/P1 的基础实现和 P2 的源码同步最小闭环。当时有 13 个可调用 MCP 入口，按角色过滤。规划范围及逐项来源在[工具和权限清单](MCP工具与权限清单.md)，交付标准见[完整计划](MCP融合实施计划.md)。

**当前实现。** [工具注册表](../../../ai/knowledge-base/scripts/kb_mcp_transport.py)共 14 项，含 `kb_identity`，可用清单随身份变化。2026-12-30 的 [v3 源码快照与 MCP 查询](源码同步与快照复测.md)覆盖 545 份项目文件，知识库测试 147 项通过。下文首轮的 13 个入口、352 份文件和原验证数量保留其当时口径。

## 已实现

| 范围 | 实际行为 | 主要代码 |
| --- | --- | --- |
| 身份 | 个人凭证仅保存摘要；到期/撤销、账户停用、角色调整立即作用于新请求和后台任务；本机初始化不走匿名 HTTP | `scripts/kb_access.py`、`mcp_admin.py` |
| 既有会员 | 验证既有 Java 登录凭证，复用唯一会员绑定；不相信凭证外自报角色，不丢失超过 JS 精度范围的会员 ID | `scripts/kb_http_access.py`、Java issuer 互通测试 |
| 权限 | HTTP/MCP 共用能力和空间/文档/项目范围；上传默认私有；原件、草稿、任务、分类标签、关联建议和历史引用均受约束 | `scripts/kb_http_access.py`、`document_server.py` |
| 检索 | BM25、SAG2 评分/提词逻辑沿用；在候选截断前过滤原文，词频/IDF/补查按可见集合计算；权限变化后重新验证 | `kb_document_search.py`、`kb_document_runtime.py`、`kb_mcp_transport.py` |
| MCP | 使用官方 SDK 的 Streamable HTTP，逐请求建立身份，列表过滤与直接调用复核，严格参数、行数/响应预算和按主体配额 | `scripts/kb_mcp_transport.py` |
| 本人数据 | `my_passengers/my_tickets/my_orders` 固定查询模板，会员条件只能由服务端绑定；无任意 SQL、无身份覆盖参数 | `scripts/kb_business_queries.py` |
| 持久任务 | 文档加工、代码刷新和资料备份；活动任务去重、租约/心跳、重启回收、有限重试、失败可见、重试和取消等待任务 | `scripts/kb_tasks.py` |
| 备份 | SQLite 一致性备份与可管理空间的原件/加工稿/发布；源变化则失败重试，不发布半份备份；不包含模型凭证或 `.env` | `scripts/kb_tasks.py` |
| 代码来源 | 仅接受维护者配置的来源 ID；本地工作区快照或独立 bare mirror fetch；不 pull/reset 用户开发目录，不执行仓库脚本 | `scripts/kb_sources.py` |
| 代码事实 | Java AST 类/方法/Controller 映射、MyBatis 静态表引用、文件全文定位和限额切片；带来源/版本/位置和静态覆盖声明 | `scripts/kb_code_extract.py`、`kb_sources.py` |
| 更新发布 | 来源指纹无变化不增发；staging 构建、数量异常检查、独立发布清单摘要、当前指针切换；旧快照保持可查 | `scripts/kb_sources.py` |
| 周期更新 | Quartz 每分钟检查已到期来源，来源默认周期 7200 秒；仅投递固定刷新任务，Python worker 执行；调度凭证只能刷新授权项目 | `KnowledgeRefreshJob`、`KnowledgeScheduleConfig`、`KnowledgeSchedulerMain` |
| 管理端 | 登录、个人凭证、用户/角色、空间/项目授权、资料可见范围、后台任务、备份、来源登记/周期/立即同步 | `knowledge.vue`、`knowledge-access.vue`、`knowledge-sources.vue` |

## 可调用工具与限制

首轮注册：`kb_ask`、`semantic_search`、`db_query`、`health`、`coverage`、`kb_status`、`kb_projects_list`、`code_search`、`code_read`、`query_class`、`find_endpoints`、`find_source_endpoints`、`query_table`。

后续[工具注册表](../../../ai/knowledge-base/scripts/kb_mcp_transport.py)新增 `kb_identity`，供已绑定会员核对本人在特定空间的身份，详见[同行资料隔离验证](../同行Agent/同行记忆与规则证据隔离联调.md)。不要把以下首轮角色计数当作所有版本的固定工具数量。

- 普通会员默认可见 7 项业务/文档入口；知识维护者默认没有源码读取和会员数据能力；开发者还要获得项目读取授权，才能调用代码入口。
- 代码入口目前显式要求 `source_id`，可附 `release_id`；搜索/定位用 `query`，代码读取用 `path/line_start/line_end`。实际 schema 以 `/kb-api/tools` 或 MCP `tools/list` 为准。
- `code_search` 当前为文件级定位；`query_table` 当前为 Mapper 引用档案。完整字段字典、调用图、UI/API/SQL 贯通和跨类型语义搜索尚未实现。
- 代码扫描器 `source-snapshot-2` 追踪同一文件内的嵌套 include。动态语句无法完整解析时保留警告，可对省去动态 where 的部分再取固定表名，标为 dynamic；不据此推断筛选条件或子查询覆盖完整。下次同步按新版本重建快照，历史快照保持可查。参见[列表映射复测](../票务后端/列表映射与座位销售图复测.md)。
- `source-snapshot-3` 修复 Java 多行 SQL 阻断同步的问题，按对象 ID 批量读取 Git 来源，并在同一来源的可信快照间复用未变文件。升级后首次同步重建索引，历史发布保持原格式。参见[源码同步与快照复测](源码同步与快照复测.md)。
- Java 注解端点返回 Controller 相对路径，不冒充带网关前缀的完整地址。Vue/JS/TS/SQL 当前主要是文件文本，未宣称已完成页面/数据语义解析。
- `db_query` 已用真实隔离 SQLite 数据验证双用户隔离；本机生产 MySQL 连接尚未配置。未配置返回 `unconfigured`，不会读取全库或制造样本。配置样例在 `config/business-data.example.json`，密码只从环境引用读取。
- 会员登录交换需要与 Java 服务相同的 `JWT_SECRET`，未配置时明确返回 503。本轮已用实际 Java `JwtUtil` 签发结果验证 Python 互通，不等于本机所有业务服务已经启动。
- 备份现阶段覆盖控制库和可管理文档空间；源码历史包的完整备份恢复、正式恢复操作与撤销状态保护仍留在恢复阶段，不能把“有备份文件”当成恢复验收完成。
- 凭证字面量仅做常见格式遮蔽；这不替代仓库本身的秘密治理。源索引只读、角色授权、输出限制和服务器目录权限仍必须同时生效。

## 后台流程状态

| 计划任务 | 状态 |
| --- | --- |
| J01 文档加工 | 已持久化执行，保留现有任务列表；重启/撤销凭证失败不再一直显示等待 |
| J02 来源刷新 | 已实现并启动 Quartz 周期入口；本机默认是显式标记含未提交内容的工作区快照；远程 Git 模式通过真实 bare-fetch 测试 |
| J04 构建发布 | 文档沿用已有引文/快照检查；源码完成数量/摘要/版本检查；不是完整 G0–G6/GA 质量体系 |
| J15 备份 | 手动任务可用，尚未配置每日备份周期 |
| 其余任务 | 夜间富化、本体候选、完整审计、SOP/记忆/反馈、联邦同步、巡检告警及恢复演练未交付，不挂空壳定时任务 |

当前票务 batch/Nacos 未启动，因此提供 `KnowledgeSchedulerMain`，复用同一 Quartz 库和 Job 独立运行，不启动整个票务环境。正式 batch 方式通过 `KB_SYNC_ENABLED=true` 启用；**两种方式只启用一种**。独立入口的 RAMJobStore 仅保存固定触发器，任务/来源周期保存在控制库中，进程重启会重新登记固定触发器。

## 验证记录

- Python 全量回归包括旧知识库、原生 PPT/PDF/OCR、个人权限、官方 MCP 协议、持久任务、源码解析/Git 镜像及 Java 登录互通；完整结果保存 `runtime/experiments/mcp-foundation-01/python-tests.log`。
- 最终 Python 全量 121 项通过，原 113 组冻结检索全部一致；前端 lint/生产构建、Quartz 新任务单测/制品打包均有记录。
- 旧冻结语料未改动，113/113 组查询的规范化结果与上轮归档一致，记录在同目录 `retrieval-regression.json`。这表示已有检索行为保留，不代表业务答案正确率 100%。
- 双用户并发相同查询仅返回本人行；覆盖伪造会员参数、管理员预热后普通用户搜索、隐藏文件/草稿/分类、凭证撤销、角色降级及项目授权要求。
- 任务覆盖活动去重、进程重建、过期租约、撤销提交者、失败备份不发布；Git 模式验证用户工作目录未被修改；修改索引和清单仍会被控制库内独立摘要阻止。
- Java `KnowledgeRefreshJobTest` 验证固定调用路径、凭证头、HTTP/1.1 和错误不记录凭证；batch 打包通过。真实联调发现 Java 默认 h2c 升级被本机 Uvicorn 拒绝，已明确指定 HTTP/1.1；此前 Python 手动请求成功不能证明 Java 周期请求也成功，故追加真实周期链路验证。
- 修复后由 Quartz 真实投递、由 `knowledge-scheduler` 身份完成了新的刷新任务，发布切换到新代码快照且 `last_error=null`；保留 7200 秒配置，没有把验证用的立即到期误存成一分钟全量扫描。结果在 `live-scheduler.json`。
- 浏览器实测已认证界面、来源状态、授权面板；390 像素下无文档横向溢出，控制台无 error。截图文件保存受浏览器工具路径限制，采用内联截图检查，没有虚构截图文件。
- 首次本机源码快照包含 352 个文件、4681 个符号、87 个 Controller 端点、74 条成功解析的表映射，另有 109 项解析警告；已在来源页面公开警告数量，不能据此宣称动态 SQL、完整字段和全调用链覆盖。
- 在受限沙箱中两个原生解析测试失败；在正常本机权限下重跑通过，未修改解析器来绕过测试。

## 启动与试用

首轮验收时采用独立环境，管理端、知识库分别使用 9002 和 8011。统一配置后使用[根目录虚拟环境和启动器](../../../config/README.md)，由运行配置提供地址。下列命令在仓库根目录执行；只启动尚未运行的服务组。

```bash
# 新环境才需要先运行 .venv/bin/python ai/knowledge-base/mcp_admin.py bootstrap。
.venv/bin/python tools/devctl start --services knowledge,frontend
# KB_CREDENTIAL 指向本人已获授权的本地凭据文件。
.venv/bin/python ai/knowledge-base/mcp_client_check.py --credential-file "$KB_CREDENTIAL"
```

已有账户不要重新 bootstrap。管理页面使用管理端的 `/knowledge`，MCP 入口为知识库服务的 `/mcp/`，Bearer 放请求头，不放 URL。

当前是手动 Bearer 凭证接入；完整 OAuth 授权服务发现、外网 TLS/反向代理和多实例部署尚未交付。原文的安全等级和性能数字没有被作为本项目结果。

代码来源从“代码来源”登记服务器已批准配置，再立即同步；维护者在“凭证与授权→用户与空间”分配角色与项目权限。[当前模板](../../../config/nacos/KNOWLEDGE/runtime.yaml)选择 `backend/`、`frontend/`、`ai/memo/`，后缀包含 `.py`。还须通过前缀、目录、后缀、文件大小等检查；`src/test` 路径和 `test_` 开头文件被排除，不代表所有命名的测试脚本都排除。

文档 CLI 现在也要求明确的维护凭证，例如：

```bash
.venv/bin/python ai/knowledge-base/kb.py --credential-file "$KB_CREDENTIAL" document --space rail-demo list
```

## 未完成的计划

当前不是“71 项全部完成”。下一阶段仍包括完整调用/业务图、八类断言生产与 G 门/C1–C5、字段级数据字典/受控任意 SQL、SOP/公式/运行态、记忆/反馈治理、联邦和完整巡检恢复。`smart_ask`、Agent、聊天状态、生成式加工、JEV、embedding 和 ES 本轮均未引入。
