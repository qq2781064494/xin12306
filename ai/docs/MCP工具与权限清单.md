# MCP 工具与权限清单

本清单配套[MCP 融合实施计划](MCP融合实施计划.md)，用于核对参考资料里的已知功能。各项实际实现与验收状态以实施记录为准，目标契约不等于功能已经交付。

当前已有首轮实现，13 个可调用入口及最小实现边界见[MCP 实施记录](MCP实施记录.md)；其余仍是目标契约。实际入参以已认证 `/kb-api/tools`/`tools/list` 为准，不将本清单等同于已实现功能清单。

参考 HTML 中的 `tool-*` 条目有 69 个，以下逐项对应；后文另外明确命名的 3 个工具另列。未列出的所谓另外 11 个工具与其他 MCP 全部 222 个工具不能凭总数补全。

用户澄清后，`smart_ask` 的多轮对话能力延后到未来 Agent 阶段，保留这一行仅作参考对照，不在当前实施与验收范围。因此是 72 个已知名称、71 个当前范围工具。定时拉代码等后台维护不依赖 Agent，随代码索引实施。

v2 补充：第 15 节给出全部已知工具的最小入参/输出；第 16 节列后台任务和不依赖 Agent 的能力。来源和遗漏对照见[MCP 逐项对照与遗漏修订](MCP逐项对照与遗漏修订.md)。

## 权限约定

- `U`：普通用户可授予，仍受项目、空间、文档、本人数据和字段范围限制。
- `D`：开发能力，只有获授权项目的代码/API/内部模型数据。
- `O`：运维能力，只有获授权环境和脱敏内容。
- `A`：知识库维护/治理能力。管理员不自动获得代码和全库数据权限。
- `/` 表示可按用途分别授予，不是只要任一角色就可读所有数据。
- “所有角色可用”也必须有有效 token；所有聚合工具的子调用不得扩大身份权限。

## 1. 代码导航：8 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `code_search` | P2 / D | Java/Vue 符号与文件 FTS；返回定位、不默认给正文；限定项目、版本、层；同名不误合并 |
| `code_read` | P2 / D | 按固定源快照、符号或行范围读取；限制行数/字节；校验路径与对象权限 |
| `code_callees` | P3 / D | 下游调用边，区分精确和推测；深度/节点预算，不能把反射缺失当成无调用 |
| `code_callers` | P3 / D | 上游调用边与来源；`reached`、可返回节点和截断分别报告 |
| `code_path` | P3 / D | 限定项目图内 BFS 路径；无路径只表示该版本图中未连接 |
| `get_call_chain` | P3 / D | 兼容项目级/类级调用链，复用同一图服务；不写死 LIMO 等参考项目 |
| `query_class` | P2 / D | 全限定类名、模块、方法签名、位置和架构角色；重名候选分开返回 |
| `ctx_pack` | P3 / D | 按预算聚合符号、调用、SQL/表与 SOP；所有子证据均检查权限 |

## 2. API 与 UI：6 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `find_endpoints` | P2 / D | Spring Controller、类/方法 Mapping、网关前缀；防重复拼接 |
| `find_source_endpoints` | P2 / D | 返回来源扫描端点及源码锚点，覆盖和错误独立于接口文档 |
| `find_api_implementation` | P2 / D | OpenAPI method+path 对源码实现；未匹配明确报告，不猜实现类 |
| `ui_chain` | P3 / D | Vue 路由/页面/API → Controller → Service；静态不可解析链路注明缺口 |
| `ui_map` | P2 / D | 页面、菜单、表单字段、列、按钮和 API 的来源地图；动态生成字段标记未知 |
| `ui_sql` | P3 / D | 页面/API → 方法 → Mapper → SQL；动态模板与已解析 SQL 分开，不伪造实际运行 SQL |

## 3. 数据库事实与查询：10 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `db_schema` | P4 / U/D | U 只见开放逻辑关系与字段；D 需模式授权；实时/缓存来源、时间和漂移明确 |
| `db_query` | P1 模板、P4 SQL / U/D | 服务端绑定会员身份；统一关系/行/列权限编译器、只读账户、时限与输出预算 |
| `db_sample` | P4 / U/D | 在同一行列权限内采样与脱敏；不把全表样本返给用户 |
| `db_stats` | P4 / U/D/O | 业务用户只得授权范围统计；物理表容量/全库规模另需运维授权 |
| `db_locate_value` | P4 / U/D | 只搜索登记的业务键及获授权关系；绑定参数、限制扫描，不泄露他人记录存在性 |
| `db_drift_check` | P4 / D/O | MyBatis 映射、DDL、数据字典及实时 schema 对比，逐项注明来源口径 |
| `er_join_path` | P4 / D | 外键/显式关联优先，列名相同仅为候选；不能当作行权限依据 |
| `dd_lookup` | P4 / U/D | 字典按表/字段/释义查；U 仅开放业务字段，保留文档与代码口径差异 |
| `query_table` | P2 / D | 固定快照的表、列、Mapper/实体与业务概念档案；不依赖实时数据库 |
| `get_sample_data` | P4 / U/D | 与统一采样/登记样本共用权限；真实脱敏、人工示例、合成示例必须有明确标识 |

## 4. 业务知识问答：10 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `kb_ask` | P1 / U/D/O | 主入口：同一主体下有限编排；业务资料用现有 SAG2；直接返回可引用证据及缺口 |
| `smart_ask` | 延后 / 未来 Agent 阶段 | 仅保留参考对照；当前不实现多轮对话、聊天历史与指代解析 |
| `semantic_search` | P1 文档、P3 分域 / U/D/O | FTS、源资料术语/缩写及 SAG2；这里不依赖 embedding 或生成式模型 |
| `vector_search` | P6 / U/D/O | 按参考实现提供稀疏 TF-IDF 余弦兼容工具；无神经 embedding/向量数据库，不替换主检索 |
| `kb_federated_search` | P7 / U/D/O | 多项目授权后有限扇出，逐项目版本/错误/耗时，部分失败不伪装全库成功 |
| `get_domain_context` | P3 / U/D | 返回可见概念/规则/流程及来源；普通用户不带内部代码映射 |
| `get_relations` | P3 / U/D | 只返回两端均可见且可验证的关系；建议边与已核验边分开 |
| `state_machine` | P3 / U/D | 状态值/转换/条件/实现证据分开；U 只见获发布业务解释，枚举值不冒充完整状态机 |
| `get_naming_pattern` | P3 / D | 从规范与代码事实归纳命名模式、给样本锚点，不按题库维护规则 |
| `coverage` | P1 基础、P6 完整 / U/D/O | 仅当前可见范围的能力、来源、陈旧与缺口；未命中不等于不存在 |

## 5. 排障与诊断：4 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `sop_route` | P5 / U/D/O | 按症状/实体检索结构化 SOP，标明适用项目、前提、锚点与校准状态 |
| `answer_card` | P5 / U/D/O | 固定证据卡，按来源版本/权限失效；不跨用户缓存实时业务结果 |
| `diagnose` | P5 / U/D/O | 只执行授权的只读步骤；支持步骤预算、超时、观察/假设/下一步分开 |
| `trace_analyze` | P5 / O/D | 授权 trace 与时间窗的跨服务时间线；脱敏并限制跨用户/环境可见范围 |

## 6. 公式与计算链：3 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `formula_search` | P5 / U/D | 获授权公式/规则及版本检索；没有外部保险源时不制造数据 |
| `query_formula` | P5 / U/D | 公式、参数、费率表及直接引用；业务解释和内部实现按权限分开 |
| `trace_calculation` | P5 / D | 端点/方法/公式/参数链；静态分析、配置引用和实测轨迹分别标识 |

## 7. 运行环境：3 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `search_logs` | P5 / O | 本地/受管日志与 OpenSearch 适配；项目环境、时间窗、敏感信息及查询预算 |
| `get_env_config` | P5 / O | Nacos/配置快照适配；敏感配置在采集/返回时处理；显示实际采集时间 |
| `get_env_pods` | P5 / O | K8s 运行态适配及本地进程 Provider；快照与实时结果分开；未配置明确失败 |

## 8. 影响分析与检查：7 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `get_impact` | P3 / D | 表/类变化的反向依赖和业务范围，有出处的路径，不宣称完整影响面 |
| `impact_simulate` | P3 / D | 按选定关系和预算传播，模拟结果/真实调用分开；循环去重 |
| `analyze_change` | P3 / D | 综合差异、代码/API/表/业务关系与已登记回归项，不凭空生成可执行命令 |
| `review_code` | P3 / D | 提交代码/diff 的引用存在性、静态风险和已知影响，不宣称替代完整语义审查 |
| `verify_code` | P3 / D | 批量抽取并核验表/类/端点/方法引用；歧义或未覆盖返回未知 |
| `check_reference` | P3 / D | 单项精确引用核验，附当前范围/版本；禁止向 U 暴露内部名称探测接口 |
| `suggest_correction` | P3 / D | 仅从有权读取的真实标识符词典提供候选，不自动改代码或事实 |

## 9. 反馈与治理：10 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `kb_feedback` | P6 / U/D/O | 绑定提交者、请求和版本，持久化待核实项；不能直接变更已发布知识 |
| `feedback_status` | P6 / U/D/O/A | 默认仅自己的反馈，管理员需处理权限；固定/驳回/待查及事件记录 |
| `sop_submit` | P6 / U/D/O | 提交草稿，审核者另行批准；锚点检查不替代内容核实，读权限不足的引用拒绝 |
| `sop_adapt` | P6 / A/D | 模板参数与目标项目锚点实例化，逐项检查；租户/私有 SOP 不自动跨项目复制 |
| `sop_plugin_info` | P6 / U/D/O/A | 当前有权使用的 SOP 包、版本、适配/核验状态 |
| `usage_insights` | P6 / U/A | U 仅本人使用；A 才看获授权聚合；脱敏、保留期限、字节与 token 估算标识 |
| `detect_gaps` | P6 / A/D | 资料覆盖、断链、孤立节点、陈旧与失败队列；只在授权项目内评估 |
| `memory_save` | P6 / U/D/O | 默认个人；团队共享显式授权；保存作者/来源/有效期；存在性与主张状态分开 |
| `memory_recall` | P6 / U/D/O | 个人和已授权团队范围召回，过期/冲突/撤销可见，不跨身份注入 |
| `memory_list` | P6 / U/D/O | 分页浏览可见记忆，可按标签/时间筛选，禁止枚举其他用户私有记录 |

## 10. 业务与代码双向桥：2 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `code_to_kb` | P3 / D | 代码符号/文件到有出处业务概念；无映射与查询失败区分 |
| `kb_to_code` | P3 / D | 业务节点/表到实现符号与 Mapper，定位到具体版本；普通用户不开放 |

## 11. 健康、项目与联邦：6 个

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `health` | P1/P7 / U/A/O | U 仅基本可用状态；管理员才见详细源覆盖、检查、依赖与任务心跳 |
| `kb_status` | P1/P7 / U/A/O | 可见项目版本/发布与降级；不泄露隐藏项目、源路径和凭证 |
| `kb_projects_list` | P1 本地/P7 联邦 / U/D/O/A | 仅已授权项目注册信息、能力和版本 |
| `kb_project_query` | P2 自检/P7 扩展 / U/D/O/A | 同一权限下按项目查询；`kind=sql` 仅允许授权索引视图，U 不得读内部代码库；画像/覆盖/历史案例有显式 kind |
| `reports` | P1 核验报告/P6 完整 / U/D/O/A | 报告索引与按 ID 读取，继承内容及来源权限，不能成为代码下载旁路 |
| `get_cross_kb_insights` | P7 / D/A | 跨项目显式关联及证据、版本、置信等级；名称相同不自动断言同源 |

## 12. HTML 后文额外命名：3 个

这些是明示扩展，不能用来声称补全标题中未说明的 11 个工具。

| 工具 | 阶段/权限 | 实施及验收重点 |
| --- | --- | --- |
| `kb_init` | P2 本地/P7 联邦 / A | 登记项目、来源和策略，启动幂等采集/核验任务；路径/远端地址来自配置允许集 |
| `formula_test` | P5 / D | 对登记的受限公式执行参数测试，限制运算/时间/规模，返回输入版本和误差口径 |
| `artf_fetch` | P5 / D/O | 工单 Provider 的查询/读取；TeamForge 等按实际数据源配置，遵守项目及工单权限 |

## 13. 非工具配套功能：全部纳入

| 功能 | 阶段 | 验收 |
| --- | --- | --- |
| 多用户 token、撤销与用途隔离 | P0 | A/B 并发，过期/撤销立即拒绝，session 不替代认证 |
| 工具列表/直接调用/聚合子调用授权 | P0 | 普通用户三条路径均拿不到代码能力 |
| 项目、空间、文档、原件和历史版本 ACL | P0/P1 | 对象 ID、Resource URI、下载链接不能绕过 |
| 行权限、列权限、只读查询与脱敏 | P1/P4 | 明细/聚合/反查/采样均受相同身份限制 |
| 查询预算、限流、字节上限和审计 | P0/P1 | 用户/工具配额，拒绝有记录，审计不记明文 token |
| TRUTH/ENRICHED/DERIVED 分离 | P2/P3 | 源快照不可被记忆/反馈改写，索引可重建 |
| 断言八类与引文/字段集/状态值核验 | P3 | 精确目标与真值来源；注入错误能被发现 |
| 依赖失效、来源口径与陈旧提示 | P3/P6 | 更新代码/文档后相关声明和答案卡进入重检 |
| ICM 工作稿、审核、版本和发布指纹 | P1/P3 | 原件保留，编辑后重检，未改输入不空增发 |
| 原子发布、预热、回滚、源包一致性 | P1/P7 | 发布中断保持旧版；单请求固定 manifest |
| 分级返回、引用切片与预算 | P1/P2 | 检索不整包返回，读取可追溯且仍需授权 |
| 中英术语、缩写、口语映射 | P3/P6 | 从源资料和审核词表来，不从测试答案来 |
| 个人/团队记忆与信任分级 | P6 | 锚点存在与结论已证实分别显示 |
| 反馈核实、修复事件及通知 | P6 | 原提交者可查，反馈不能直接污染事实 |
| SOP 平台/项目分层和跨项目适配 | P6/P7 | 每个目标锚点核验，私有资产不自动共享 |
| 高频问题晋升答案卡 | P6 | 先候选/审核，来源变化失效，不缓存跨用户业务值 |
| 定时拉代码、仓库/分支和同步周期配置 | P2 | Quartz 投递到持久任务，受管镜像 fetch 固定 commit，不操作用户开发工作目录 |
| 变更检测、增量扫描和依赖重检 | P2 基础/P3 扩展 | 新增/修改/删除/重命名正确，解析器变化触发重建，保留人工解释 |
| 自动检查发布与旧版保留 | P2 | 通过才切换，新版失败仍可查旧版；记录拉取/索引/发布三个 commit 状态 |
| 来源同步任务与管理界面 | P2 | 最近成功、心跳、失败阶段、立即同步、重试和回滚可见且受权 |
| 数据库/运行态/反馈等周期任务 | P4/P5/P6 | 依赖按来源配置，失效显示陈旧；不把拉取成功冒充发布成功 |
| 快检/周检/月检、红门与心跳 | P7 | 超期告警、发布门真阻止切换，保留失败记录 |
| 只读自检 SQL、核验报告与未完工区 | P1 报告/P2 索引视图/P3 矩阵 | 管理授权视图可自查，不提供全库导出入口 |
| 来源/发布/路径规范与项目层标签 | P2/P3 | 不因同名、迁移路径、旧项目命中而错关联 |
| 运行态/数据库断线快照降级 | P4/P5 | 返回快照时间与失效原因，不冒充实时 |
| 数据画像、质量规则和覆盖评估 | P4/P6 | 仅授权数据和有来源规范；无数据明确缺口 |
| 历史变更记录与工期案例检索 | P6 | 人天有出处，相似案例和估算区间分别显示 |
| 统一项目/资产注册与来源归属 | P7 | 项目、来源、版本、锚点、使用次数可追踪 |
| 跨主机元数据/授权资产同步 | P7 | 事件去重、来源归属、冲突处理、删除/撤销传播 |
| 成员 MCP 路由与故障隔离 | P7 | 有限扇出、受权身份、超时/局部失败报告 |
| 令牌/字节/调用性能计量 | P6 | 估算注明算法，不把估算当实际模型账单 |
| 安全与失败注入验收 | 全程 | 自有测试环境验证权限/只读/路径/输入/输出限制，不沿用参考自评分 |

## 14. 仍需补齐的参考信息

| 缺失项 | 对后续工作的影响 | 当前可继续的部分 |
| --- | --- | --- |
| 80 工具中未列出的 11 项名称与 schema | 无法证明与该快照全部接口一一兼容 | 已知 69+3 项与权限闭环 |
| 其他 MCP 的完整 `tools/list`、API 及输出示例 | 不能按 222 总数宣称覆盖，也不能直接连通其私有平台 | Provider 约定、已有项目本地实现 |
| 原安全报告完整 47 项控制点 | 无法声称逐项复刻或获得其 L4/L5 等级 | 本项目明确的权限、数据和运维验收 |
| 未附带的自检 SQL、原工具源码、平台数据 | 无法直接复用原实现、私有内容及业务规模 | 自建本项目适用的扫描、查询、检查和测试 |

获取这些资料后只补充差异清单和契约，不推翻已确定的身份、权限和证据模型。任何未知项都不能用空壳工具、虚构生产数据或参考材料的性能数字冒充完成。

## 15. 全部已知工具的最小契约

这是本项目拟实现的契约，不声称已取得原 MCP 的精确 JSON schema。`?` 表示可选；所有工具共用受约束的 `project/space` 选择，快照类工具可指定允许的 `release_id`，实时类工具返回实际观测时间。调用者不能提供身份、角色或用以覆盖权限的会员 ID。

所有输出还带统一状态、grounding、范围、版本、时间、截断和降级原因。列表默认分页；写草稿/记忆/反馈工具支持幂等键。范围未指定时采用账户已配置默认值，有歧义则返回候选选择，不能悄悄跨项目或 schema 查询。

| 工具与最小入参 | 关键输出/特殊约束 |
| --- | --- |
| `code_search(query, type?, layer?, limit?, cursor?)` | 符号/文件定位、类别、版本、行范围；规范化名称重试/相近真实名独立标记，不返回正文 |
| `code_read(ref, symbol?, line_start?, line_end?)` | 固定快照行切片、符号定位/文本回退方式、截断；路径歧义不自动任选 |
| `code_callees(symbol_ref, depth?, limit?)` | 下游节点/边、锚点、精确/推测等级、未解析/截断 |
| `code_callers(symbol_ref, depth?, limit?)` | 上游节点/边、reached 与 returned 分开 |
| `code_path(from_ref, to_ref, max_depth?)` | 路径与每条边证据；仅图内不连通而非现实不存在 |
| `get_call_chain(symbol_ref, direction?, depth?)` | 项目/类级兼容调用链、版本与覆盖 |
| `query_class(name_or_id, module?)` | 重名分组、完整签名、路径/角色/方法档案 |
| `ctx_pack(object_ref, budget?)` | 有限符号/上下游/表/SOP 上下文及遗漏原因，不执行修改 |
| `find_endpoints(query, method?, path?, limit?)` | method/path、Controller/方法、网关前缀和来源 |
| `find_source_endpoints(query, limit?)` | 源扫描端点、文件锚点和扫描覆盖 |
| `find_api_implementation(operation_ref)` | OpenAPI→源码映射、未匹配或歧义原因 |
| `ui_chain(page_or_endpoint, depth?)` | 页面→API→Controller→Service 证据链 |
| `ui_map(query, page_ref?, limit?)` | 页面、菜单、表单/列/按钮、API 和来源 |
| `ui_sql(page_or_api_or_table, limit?)` | 页面→调用→Mapper/SQL 模板和定位，不假称为已执行 SQL |
| `db_schema(relation, datasource?, schema?)` | 允许字段/类型/约束/索引、来源/缓存时间；U 只见开放逻辑关系 |
| `db_query(query_id_or_sql, params?, datasource?, schema?, limit?)` | query_id 与 sql 二选一；自动绑定主体，实际 schema/列/行/范围和截断 |
| `db_sample(relation, columns?, limit?)` | 授权范围内脱敏真实样本、采样方式/时间 |
| `db_stats(relation, metrics?)` | 授权行统计；物理容量指标另需 O 权限 |
| `db_locate_value(value, key_type?, relations?, limit?)` | 获授权业务键的关系/字段命中和角色；限制扫描，不能报告他人存在性 |
| `db_drift_check(relation?, sources?)` | Mapper/DDL/字典/实时源逐项差异和时间 |
| `er_join_path(from_relation, to_relation?, key?, depth?)` | 外键/已确认关联路径；同名列候选单列，不作安全规则 |
| `dd_lookup(query, kind?, datasource?)` | 表/列/描述三级命中、码表桥及来源口径 |
| `query_table(name_or_id, datasource?)` | 固定事实中的表列、Mapper/实体、业务概念 |
| `get_sample_data(relation, mode?, limit?)` | 真实脱敏/登记示例/合成示例明确区分；合成不能冒充实时降级 |
| `kb_ask(question?, mode?, evidence_ids?, category?)` | query 模式返回可作答证据/缺口；read 模式按已获授权引用读取；mode 互斥要求明确 |
| `smart_ask(延后)` | 当前不注册、不实现会话或指代解析；只作原文对照 |
| `semantic_search(query, domains?, limit?)` | 文档/代码/概念/SOP/表/公式的受权召回与证据，保留匹配方式 |
| `vector_search(query, domains?, limit?)` | 稀疏 TF-IDF 余弦分数，明确非 embedding，不替代主检索 |
| `kb_federated_search(query, projects?, domains?, limit_per_project?)` | 每项目命中、版本、错误、覆盖与总截断；先核授权再扇出 |
| `get_domain_context(domain, limit?)` | 获授权实体/流程/规则与引用，内部实现按权限裁剪 |
| `get_relations(node_ref, types?, direction?, depth?)` | 两端可见的关系/锚点，候选和已确认关系分开 |
| `state_machine(entity_ref)` | 状态值、转换、条件、实现/说明来源及未知 |
| `get_naming_pattern(domain, kind?)` | 规范、代码模式、真实样本及适用边界 |
| `coverage(domain?, detail?)` | 当前可见覆盖、来源、已知缺口/未索引/陈旧项，不给隐藏资产规模 |
| `sop_route(symptom, entities?, top_k?)` | 前提、steps/expect/budget、calibrated、anchors_validated、陈旧状态 |
| `answer_card(card_ref_or_query, params?)` | 卡版本、前提、证据、依赖和失效；实时值按当前身份重新查询 |
| `diagnose(sop_ref_or_symptom, params?, budget?)` | 授权只读步骤观察、失败/停止、候选假设和 next_checks；步骤不是自由计划 |
| `trace_analyze(trace_id, environment, time_range)` | 跨服务时间线、脱敏观察、协议/知识引用和缺失服务 |
| `formula_search(query, category?, rate_table?, limit?)` | 公式 ID/说明/参数/版本/来源，不制造业务公式 |
| `query_formula(formula_ref)` | 定义、依赖、参数/费率表、业务解释与内部实现的可见范围 |
| `trace_calculation(object_ref, inputs?, depth?)` | 端点→方法→公式/参数的静态或实测链，区分两者 |
| `search_logs(query_or_trace, environment, time_range, limit?, cursor?)` | 授权环境脱敏日志、实际窗口、续页与缺口；不默认整段无限 tail |
| `get_env_config(environment, app?, keys?)` | 授权配置的脱敏值/来源、采集时间和陈旧标记 |
| `get_env_pods(environment, app?, namespace?)` | K8s 或本地 Provider 的状态快照、映射与来源类型 |
| `get_impact(object_ref, depth?)` | 反向受影响对象及路径、规则与覆盖边界 |
| `impact_simulate(object_ref, change?, edge_types?, depth?)` | 模拟传播/假设、截断和证据，不写业务数据 |
| `analyze_change(object_ref_or_diff, base_ref?)` | 代码/API/表/规则影响和已登记回归项，真实/候选分开 |
| `review_code(code_or_diff, base_ref?)` | 引用检查、静态问题、上游影响和相关 SOP，不宣称完整语义审查 |
| `verify_code(code_or_diff)` | 可解析引用的逐项核验、anchor_miss/unknown/ambiguous |
| `check_reference(kind, reference, source_kind?)` | 精确匹配、候选与来源口径，D 权限下执行 |
| `suggest_correction(kind, text, limit?)` | 只从可见真实标识符字典提供候选，不直接改代码 |
| `kb_feedback(request_id, rating, comment?, evidence_ids?)` | 本人反馈 ID/状态/原发布，不能关联他人请求 |
| `feedback_status(feedback_id?, cursor?)` | 本人或获授权处理范围的状态、事件、修复发布及通知 |
| `sop_submit(draft, anchors, visibility?)` | 草稿 ID、入库核验/拒绝原因与审核状态，不能直接发布 |
| `sop_adapt(template_ref, target_project, mappings, dry_run?)` | 逐锚点适配/缺失及目标草稿，不自动越过共享策略 |
| `sop_plugin_info(package_ref?)` | 可用包版本、平台/项目层和适配核验结果 |
| `usage_insights(time_range, group_by?, filters?)` | 本人或获授权聚合的使用/拒绝/时延/字节/估算 token |
| `detect_gaps(domain?, types?, limit?)` | 矩阵空缺、孤立、断链、陈旧和加工缺口/待办 |
| `memory_save(note, anchors?, visibility?, tags?, expires_at?)` | 笔记 ID、锚点/主张状态与可见范围；默认个人，不能自动升级可信度 |
| `memory_recall(query, tags?, limit?)` | 可见笔记及相关度/信任/陈旧/冲突，不保存聊天历史 |
| `memory_list(tags?, time_range?, cursor?)` | 可见笔记分页、作者/时间和状态 |
| `code_to_kb(code_ref, limit?)` | 代码→业务概念/流程/规则，明确无映射与失败 |
| `kb_to_code(node_or_table_ref, limit?)` | 业务/表→具体版本符号/Mapper/实现 |
| `health(detail?)` | 活性、就绪、依赖/任务概况；详细统计需管理权限 |
| `kb_status(detail?)` | 可见项目的发布版本、来源时间、门状态和降级 |
| `kb_projects_list(cursor?)` | 获授权项目、能力、Provider 状态和版本 |
| `kb_project_query(kind, query_or_ref?, params?, cursor?)` | search/tables/sql 自检；profile/compliance/changes/estimate 扩展类型各自 schema 和授权 |
| `reports(query?, report_id?, mode?, cursor?)` | 报告定位或受权切片，包含核验/审计/变更/恢复报告 |
| `get_cross_kb_insights(projects?, object_ref?, limit?)` | 显式跨项目资产/表/公式关系及逐边来源、版本和权限 |
| `kb_init(project_config_ref, dry_run?)` | 登记来源/策略、初始核验与任务 ID；配置引用来自维护允许集 |
| `formula_test(formula_ref, inputs, expected?, tolerance?)` | 受限表达式结果/误差/版本/预算；不允许任意脚本或库调用 |
| `artf_fetch(ticket_ref_or_query, provider?, limit?)` | 工单标题/字段/根因/来源与权限，凭证只在连接器端 |

## 16. 后台完整性与扩展能力

后台任务按主计划 J01–J21 实施，每项都有持久状态、权限、失败处理和检查报告，不藏在工具名称后面。管理 HTTP/API 负责配置来源/周期、处理审核、查看任务、发布与恢复；MCP 读工具可提供对应状态，受限写工具只提交草稿或触发已登记任务。

| 能力 | 具体承接 | 验收边界 |
| --- | --- | --- |
| 八类断言和七段模板 | 主计划 9.6 | 明确字段/段落→断言、唯一对象/来源/版本，未经提取不算已验证 |
| G0–G6 与权限 GA | 主计划 9.7 | BLOCKED/拒发/拒收/告警不同动作真实触发 |
| C1–C5 | 主计划 9.8 | 状态/权限/数据/API/配置一致性与未知分别报告 |
| 夜间加工与本体挖掘 | J03、9.9 | 规则/人工工作包，实体/规则/事件/生命周期/文档映射，重建不丢 |
| 数据画像/质量/多库评估 | P4/P6/P7，project_query 的 profile | 缺失率/分布/规则结果，仅授权数据，汇总不泄露他人记录 |
| 规范覆盖/监管映射 | P6，project_query 的 compliance | 条目→源证据/实现/未知；不是自动法律合规结论 |
| 历史变更与估算 | P6，project_query 的 changes/estimate | 实际人天与出处、同口径样本和区间，不捏造历史 |
| 方法登记 | P6/P7 资产注册与管理报告 | 输入/步骤/产出/验收/版本，可追溯；不执行任意方法文档命令 |
| Oracle/PLSQL、JSP/React、外部业务 API | P7 扩展 Provider | 资料/权限/接口到位后联调；不把源码摘要中的私人系统当成现有数据源 |
| 同机/分离部署与离线双来源 | 主计划 15.1 | 发布索引/源包版本绑定，快照明确来源/时间；授权失败不降级放行 |
| 备份/恢复/清理 | J15/J16/J18、15.2 | 人工经验可恢复，原始资产不被派生缓存清理误删，旧 token 不复活 |
| 管理页面与交付 | 主计划 16/17 | 所有角色、工具、后台任务、拒绝发布和通知状态可演示 |
