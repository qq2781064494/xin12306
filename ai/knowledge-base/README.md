# 12306 知识库：ICM 组织知识，SAG2 按问题补齐证据

当前部署配置统一由 Nacos 管理，使用仓库根目录的独立 `.venv` 和依赖锁文件；本目录旧虚拟环境不再是标准入口。启动、配置分组、公开前端代理和中间件复用以 [统一配置入口](../../config/README.md) 为准，下面历史实验中的环境变量方式不作为当前服务的配置来源。

## 文档知识库

从本地文件开始，依次保存原件、识别格式、选择分类与标签、整理 ICM 笔记、检查、演示发布。查询通过 `kb.search(question, space=..., channel="demo")` 使用 BM25 和 SAG2 算法评分，返回可回溯到文档版本和位置的原文。详见[文档知识库设计与完整命令](../../docs/模块文档/知识库/文档知识库设计.md)和[加工契约](documents/CONTEXT.md)。

在仓库根目录查看本地示例。首次部署按下文说明安装分词依赖，在新空间按设计文档的命令上传和发布资料。

```bash
.venv/bin/python ai/knowledge-base/kb.py --credential-file ai/knowledge-base/runtime/bootstrap-credential.json document --space rail-demo list
.venv/bin/python ai/knowledge-base/kb.py --credential-file ai/knowledge-base/runtime/bootstrap-credential.json ask '单独使用席位' --space rail-demo --channel demo --candidate-k 1
```

管理端“知识库”已支持上传、分类、版本、后台加工、ICM 笔记修订、检查、演示发布和检索。TXT、PDF、PPTX、旧 PPT、Markdown 和编号 FAQ 网页均有本地解析路径；扫描页使用离线 OCR。用户资料和草稿保存在 `library/<space>/`，`extractions/` 保存冻结正文和引证单元。此文档流程使用算法加工与算法评分，不调用生成式模型。下文保留原有固定数据集与 JEV 实验记录。

### 启动管理端

在仓库根目录安装独立依赖并启动文档服务：

```bash
python3 -m venv ai/knowledge-base/.venv
ai/knowledge-base/.venv/bin/python -m pip install -r ai/knowledge-base/requirements-documents.txt
ai/knowledge-base/.venv/bin/python ai/knowledge-base/document_server.py --port 8011
```

另一个终端进入 `frontend/admin/`，运行 `npm run admin-dev`。打开终端打印的地址加 `/knowledge`。默认端口为 9001，被占用时 Vue 会选择其他端口；开发代理把 `/kb-api` 转发到本机 8011。正式部署时需为同一路径配置反向代理。

旧 PPT 需要已安装的 LibreOffice（`soffice`）。图片文字优先使用本地 Tesseract 及对应语言包；macOS 未安装 Tesseract 时，使用 Apple Vision，首次运行由 Command Line Tools 编译识字程序。关闭“识别图片文字”即可仅取原生文字。离线 OCR 仍是文字识别算法，与大模型加工分开。

本次机器的独立依赖下载遇到网络错误，当前 `.venv` 通过 `--system-site-packages` 复用已有 `/opt/anaconda3/envs/ailearn` 的解析与服务依赖；没有修改该环境。迁移机器时按上述 requirements 安装，不依赖这个本机路径。实施与验证结果见[实现记录](../../docs/模块文档/知识库/文档知识库设计.md#实施与问题复盘)。

### 检索准备与缓存

新文档发布时，把词频、倒排关系和各分类的 IDF 统计写入发布索引，受原有索引摘要保护。查询按发布版本复用原文、概念导航和统计，使用独立的只读 SQLite 连接。没有按问题缓存答案，排序、补查词及候选预算保持原规则。

API 启动时预热各空间的最新发布，发布接口返回前预热新版本。旧发布不改写原文件，首次准备会把可重建的统计保存在 `library/<space>/search-cache/`，后续进程可复用。可在仓库根目录主动准备最新或历史版本：

```bash
ai/knowledge-base/.venv/bin/python ai/knowledge-base/kb.py document --space rail-demo warm-search
ai/knowledge-base/.venv/bin/python ai/knowledge-base/kb.py document --space rail-demo warm-search --release RELEASE_ID
```

默认最多缓存 4 份发布、512 MiB 的保留 Python 对象，可通过 `KB_DOCUMENT_CACHE_ENTRIES` 和 `KB_DOCUMENT_CACHE_MB` 调整。超过容量的版本可查询但不保留在缓存；这个上限不包含正在执行或加载的请求、分词器及 SQLite 自身内存，不是整个进程的 RSS 上限。独立 CLI 命令不共享进程缓存，常驻 API 才能持续复用。

查询仍检查发布文件的大小、修改时间、inode 等属性；文件变化会重新校验摘要，不使用旧缓存。新发布、不同空间和不同分类相互隔离。完整对照和边界见[文档检索性能优化记录](../../docs/模块文档/知识库/文档检索性能优化.md)。

## 12306 数据集

原有设计见 [知识库 MVP 方案](../../docs/模块文档/知识库/12306-知识库-MVP方案.md)。

默认演示版本使用 [客服知识与场景问答数据集](datasets/railway-customer-service-v1/README.md)。一次 `kb.py ask` 可以检索 263 条官方 FAQ、115 条规程条文和 3,423 条站点记录，共 3,801 条来源依据。130,395 条派生问答用于离线测评，历史车次不在数据包内。

## 当前可运行能力

- 四阶段工作流校验输入文件和来源版本，提取规程中的本版条号引用，冻结语料和索引后切换演示版本。
- FAQ 和规程通过 SQLite FTS5/BM25 检索。站点通过站名、拼音、缩写和电报码查询。遇到有多个候选的缩写时，返回候选和澄清问题。
- 单次搜索优先沿相关条号补查。没有可跟随的引用时，从首轮证据取原文关键词再搜一轮。联程退票会在条件未知时附上具体追问。实时状态返回工具需求。
- 用同一批本地回归题比较单轮、条号补查和带关键词补查时的证据完整率、分流和耗时。
- 可选 JEV 评分：通过 oMLX 判断首轮与每轮补查的候选，用模型分数选择种子和扩展词；评分服务失败时整次查询退回原算法。

## 文档怎么存

`datasets/railway-customer-service-v1/raw/` 保存原始快照，`sources.json` 记录原网址、快照路径和哈希。`corpus.jsonl` 每行保存一条完整 FAQ、一个规程条文或一条站点记录。每条有 `id`、`record_type`、`title`、`text` 和 `source_ids`，以及适用的范围、条号或 FAQ 位置。SQLite FTS5 索引从这批记录生成。

## 一键运行

使用 Python 3.10+ 和支持 FTS5 的 SQLite。本文及本知识库其他文档中的 `knowledge-base/...` 命令均以仓库的 `ai/` 为工作目录，从仓库根目录先执行：

```bash
cd ai
```

如果在仓库根目录直接运行，为这些路径加上 `ai/` 前缀，例如 `python3 ai/knowledge-base/kb.py status`。

```bash
# 发布全量演示版本并生成对照报告。
python3 knowledge-base/kb.py demo

# 在一次搜索中查看联程退票的主条款和引用条款。
python3 knowledge-base/kb.py ask \
  '第一程晚点，联程票分开退有什么限制？' --channel demo

# 对当前版本重复评测，无需重建索引。
python3 knowledge-base/kb.py evaluate

# 查看演示与正式发布指针。
python3 knowledge-base/kb.py status
```

报告写入 `runtime/reports/latest-demo.md` 和 `latest-demo.json`。加上 `--max-hops 0` 可在 `ask` 查看单轮结果。加上 `--save-trace` 可保存本次查询中的候选和引用路径。Python 调用入口为 `kb.search(question, context=..., channel="demo")`。

## 本地 JevStyle 评分

使用 `--judge jev` 调用 oMLX 中已下载的 `Jev-Style-Qwen3.5-2B-Decision-MLX-bf16`。首轮与每轮补查都进行模型判断。原问题、明确的用户条件和此前证据随轮次保留。默认选项仍是 `--judge rules`。

```bash
# 仅 SAG2 词语扩展需要固定版本中文分词器。
python3 -m pip install -r knowledge-base/requirements-retrieval.txt

python3 knowledge-base/kb.py ask \
  '小孩没到六岁，单独占个座位，买票时用谁的证件？' \
  --channel demo --judge jev --save-trace

# 原算法、同一 SAG2 循环的算法控制组、真实 JEV 三组对照。
python3 knowledge-base/kb.py evaluate --judge jev

# 已冻结的 12 道口语复测题，不用于编写题型特例。
python3 knowledge-base/kb.py evaluate --judge jev \
  --cases knowledge-base/retrieval/evaluation-holdout.json
```

默认服务地址为 `http://127.0.0.1:8000/v1`，模型 ID 与上文一致。调用侧只使用 Python 标准库，模型生命周期由 oMLX 管理。可通过 `JEV_BASE_URL`、`JEV_MODEL` 和 `JEV_API_KEY` 覆盖配置。仅在连接本机 loopback 且没有显式密钥时，读取本机 `~/.omlx/settings.json` 的鉴权配置。也兼容已提供的 `EMBEDDING_BASE_URL` 与 `EMBEDDING_API_KEY` 作为后备配置；实际调用 `/v1/chat/completions` 获取判断分数。

初始预算为每轮最多 20 条评分、3 条种子、4 个扩展词，每词最多 4 个命中，初查后最多补查两轮，每次查询最多 60 次判断。请求并发为 1。`JEV_TIMEOUT_SECONDS` 默认为 30 秒，`JEV_QUERY_TIMEOUT_SECONDS` 为 120 秒，`JEV_MAX_PROMPT_CHARS` 为 16000 字符；超出预算时有明确记录。

SAG2 保护 BM25 初查前五条和历轮种子，按本轮分数重排，不用固定 0.5 阈值淘汰低分候选，也不取历史最高分。原文分词与 TF-IDF 产生补查线索，前十候选使用 DPP 多样性排序。没有题型专用候选白名单或答案完整规则。

默认 `--stop-policy converged` 按检索状态停止，并在单次查询内复用完全相同的模型输入。变化的上下文必须重新判断。`--stop-policy budget` 关闭复用，用作控制。两种方式都不会从检索停止推断答案完整。需要封存对照时给评测加 `--experiment-dir`，已有实验不可覆盖。

模型使用配套客户端的 `[State]`、`[Question]`、A/B 选项格式，只生成一个 token，并从真实返回的两个选项 logprobs 计算相对概率。缺少选项、超时或接口错误时，重新用原算法运行原问题。返回 `requested_judge`、`effective_judge`、`degraded` 和具体失败原因。低相关分数属于正常判断。结果仍只声明已有的证据覆盖范围。

对照报告为 `runtime/reports/latest-jev-regression.md` 和 `latest-jev-holdout.md`，同名 JSON 保留每轮评分及引用原文。报告分别记录实际 JEV 评分与降级结果。站点精确查询及纯实时问题直接分流，不调用模型。

### 修复前基线

| 方式 | 61 题回归的标注证据完整度 | 12 题口语测试的标注证据完整度 | 回归 P95 |
| --- | --- | --- | --- |
| 原算法 | 51/51 | 9/10 | 9.0 ms |
| 相同 SAG2 循环的算法控制组 | 45/51 | 8/10 | 14.2 ms |
| 本地 BF16 JEV | 43/51 | 7/10 | 20.16 s |

分母只包括有标注依据的题目。三组回归动作及追问均为 61/61，口语题均为 11/12；这批口语改写题由本项目自编，已经参与历史诊断，不再作为未见数据。以上指标只核对标注来源组，不能当作通用客服正确率。旧评测未发生服务降级；未监听端口的独立故障验证能自动返回原算法证据并标明原因。

旧版儿童占座问题共 51 次判断、约 16.69 秒，原算法约 9.2 ms。部分必要证据已评分却被阈值、候选淘汰或先截断后过滤丢弃。修复过程、被撤回的题型特例及同一模型的新实测统一记在[修复记录](../../docs/模块文档/知识库/SAG2-retrieval-repair-2026-12-12.md)。旧报告封存在 `runtime/experiments/sag2-repair-20261212-01/before/`，`latest-jev-*` 始终表示最近完成的真实复测。

### 通用机制修复后的复测

同一 BF16 模型及提示、相同来源和题集实测：JEV 回归完整度 **40/51**、P95 **25.52 秒**；口语完整度 **7/10**、P95 **26.45 秒**。均无服务降级。原算法仍为 51/51 与 9/10，P95 分别为 8.67ms、21.24ms。

候选保护、当前分数重评、分词扩展和 DPP 已按固定预算实现；撤回了题型专用停止与候选白名单，58 项测试通过。但候选池保留改善未转化为最终引用改善，通用停止在本轮没有提速收益。当前 JEV 继续作为实验选项，默认原算法保留。所有退步及中间撤回尝试见[修复记录](../../docs/模块文档/知识库/SAG2-retrieval-repair-2026-12-12.md)与[73 题逐题对照](runtime/experiments/sag2-repair-20261212-03/comparison.md)。

也可以逐阶段执行。每次构建使用新的 `--run-id`。

```bash
python3 knowledge-base/kb.py ingest --run-id example-001
python3 knowledge-base/kb.py curate --run-id example-001
python3 knowledge-base/kb.py validate --run-id example-001
python3 knowledge-base/kb.py publish --run-id example-001 --channel demo
```

`python3 knowledge-base/kb.py demo --sample` 运行旧 26 条样本与 7 篇概念笔记的回归，保留默认全量演示指针。可以用命令返回的 `release_id` 加 `--release` 查询旧快照。

## 发布状态

- 全量语料当前用于 `demo`，返回 `pending_demo_only` 和冻结日期。规程或 FAQ 没有可判定的任务条件时返回 `evidence_only`，供读取原文。
- 查询默认使用 `production`。正式渠道的审核文件绑定知识包哈希、条目哈希与有效期，目前没有正式发布。

旧知识加工流程的正式发布接口如下，审核文件结构见 [发布契约](release/CONTEXT.md)。

```bash
python3 knowledge-base/kb.py publish \
  --run-id YOUR_VALIDATED_RUN --channel production --review YOUR_POLICY_REVIEW.json
```

## 入口

| 要看什么 | 文件 |
| --- | --- |
| 两种方法如何组合 | [总体方案](../../docs/模块文档/知识库/12306-知识库-MVP方案.md) |
| 默认数据 | [客服数据说明](datasets/railway-customer-service-v1/README.md)、[数据清单](datasets/railway-customer-service-v1/manifest.json) |
| 原始数据下载核验 | [获取记录](references/acquisition.md) |
| 26 条原始问答的可读预览 | [FAQ 预览](data/processed/faq-preview.md) |
| 结构化知识示例 | [知识目录](knowledge/CONTEXT.md) |
| 检索规则和输出 | [检索设计](retrieval/CONTEXT.md) |
| 测评集和旧样本规则 | [全量检索回归题](retrieval/evaluation-cases.json)、[旧样本任务契约](retrieval/task-contracts.json) |
| 模型字段与状态 | [数据模型](schemas/data-model.md) |
| 两个参考仓库及固定版本 | [版本清单](references/lock.json) |
| 工作流与查询入口 | [kb.py](kb.py) |
| 全量检索实现 | [kb_customer_search.py](scripts/kb_customer_search.py) |

## 本地验证

```bash
# 检查主语料和派生问答的数据完整性。
python3 knowledge-base/scripts/build_customer_kb.py check

# 测试发布、分流、追问、引用和旧样本工作流。
python3 -m unittest discover -s knowledge-base/scripts -p 'test_*.py'
```

`data/processed/` 和 `data/evaluation/` 是生成结果。修订抽取逻辑、来源或人工标注后重新生成，不手工修改生成文件。

## 事实边界

本项目没有取得原版 RailBench-12306 或论文中的 64,700 问题对；本地数据使用独立名称。官方网页的抓取日期不代表政策生效日期。工作知识仍为 `draft`；本地演示发布不改变其业务审核状态。规则评分器只执行已声明条件和事实，不能替代开放语义理解或业务审核。

## 多用户 MCP 与权限

现有文档 HTTP API 现已要求个人凭证，匿名请求返回 401。启动、维护凭证位置、代码来源周期更新、实际工具和剩余范围见[实施记录](../../docs/模块文档/知识库/MCP实施记录.md)。首次初始化使用 `mcp_admin.py bootstrap`；凭证只写本机私有文件，不在 URL 或日志中传递。

```bash
.venv/bin/python -m pip install -r requirements-mcp.txt
.venv/bin/python mcp_server.py --port 8011
.venv/bin/python mcp_client_check.py --credential-file runtime/bootstrap-credential.json
```

文档维护 CLI 使用全局 `--credential-file runtime/bootstrap-credential.json` 参数。内部 `search_documents` 是受信任构建/评测接口，外部调用走已认证的 `ToolService` 或 HTTP/MCP 入口。

### 同行 Agent 读取证据

同行助手使用本人独立的 KB Bearer 凭据，通过 `/mcp` 或 `/mcp/` 连接。两个路径均直接提供 Streamable HTTP，不需要携带凭据跟随重定向。已登录会员可在可信界面通过 `POST /kb-api/auth/exchange` 换取 KB 凭据；换取凭据不会自动授予文档空间或其他会员的权限。

1. 客户端发现只读工具，先调用 `kb_identity({"space":"team"})`。凭据需有 `knowledge.read`、会员绑定及对应空间授权。返回的 `data.member_id` 为字符串，`data.space` 是本次已授权的空间。不能通过参数覆盖会员身份。
2. [同行连接器](../agents/travel/mcp_clients.py)核对当前会员和空间，匹配后才用同一凭据调用 `kb_ask`。每次请求重新认证，检索独立校验空间权限、文档可见性及引文来源；前一次身份检查不是新授权。
3. 引文仅代表已检索到的原文，`coverage=unverified` 不表示规则已经核实。票务库存和订单不从此通道读取。

在仓库根目录运行 `.venv/bin/python -m unittest discover -s ai/knowledge-base/scripts -p test_agent_mcp.py -v`。测试使用官方 MCP 客户端和服务端、临时账号与临时私有文档；ASGI 在进程内传输，不访问实际部署或用户资料。
