# 多人同行 Agent：使用反馈接入 GPRSI

## 日常使用（当前已启用）

[用户端](http://127.0.0.1:9000/trips) 与 [独立入口](http://127.0.0.1:18028/trips) 都以正常会员登录，独立标签页按需重新登录。两个入口共用 `runtime/daily/trips.db`。此前 `18026/18027` 为演示，不参与日常学习。反馈条件和验收记录见 [GPRSI 日常规则](/Users/weijiaxin/Documents/pythonwork/gprsi/RSI-LIVE.md)。

当前本机原 8008 网关未配置同行。本地仅给 `/agent-api` 接入 18029 独立 Java 网关，沿用项目会员令牌校验并签发短时断言，转到 8010；没有真实出票和查票入口。独立页面仅代理必要登录路径及同行接口。会员服务和 Nacos 沿用原项目，登录启动项只维护 GPRSI、同行网关、同行 API 和独立页面，不维护原有 9000 前端和 8008 会员网关。

```sh
# 在 xin12306 根目录执行。仅作维护，日常不需要手动运行实验。
.venv/bin/python -B tools/daily_stack.py status --gprsi /Users/weijiaxin/Documents/pythonwork/gprsi
# 如需停止登录自启并关闭这四个服务：
.venv/bin/python -B tools/daily_stack.py uninstall --gprsi /Users/weijiaxin/Documents/pythonwork/gprsi
# 恢复用户登录启动：
.venv/bin/python -B tools/daily_stack.py install --gprsi /Users/weijiaxin/Documents/pythonwork/gprsi
```

首次配置其他机器需先构建用户端、Gateway、GPRSI，确认基础设施和已登录的模型客户端可用，运行 `.venv/bin/python -B tools/connect_daily.py --gprsi /绝对路径/gprsi` 一次，再安装登录项。受管用户端已有 9000 进程时用 `.venv/bin/python -B tools/daily_web_devctl.py restart` 加载代理。只允许配置文件和密钥本人读写。若停用绑定，先停止日常服务，将私有开关 `config/local/gprsi-live.json` 中 enabled 改为 false，再重启用户端恢复原代理。

## P3 优化器实验

参见 [GPRSI 实验报告](/Users/weijiaxin/Documents/pythonwork/gprsi/RSI-P3.md) 和 [策略实验页](http://127.0.0.1:4765/#rsi/optimizer)。评测入口位于 [benchmark/optimizer](../../../ai/agents/benchmark/optimizer/)。这里的 O1、O2、O3 表示改进任务的调度策略，区别于 P2 下发的业务提示版本。O3 只在隔离队列合并同一版本相邻的元、分校验，业务表单仍要求本人核对保存。

## P2 提示词灰度（仅演示）

在 GPRSI 目录运行 `node dist/cli.js rsi bind --root /绝对路径/xin12306 --prompts`，同时取得 `tokenFile` 和 `readTokenFile`。前者仅上报，后者仅读演示版本。新版本使用迁移 `0003_prompt_evidence`，正式服务升级时需先按下文执行 `travel migrate`。已有模型服务不自动承接演示灰度。

```sh
# 本机示例，在 ai/agents 下启动 P2 演示。其他工作区使用实际绑定返回的两个文件路径。
export GPRSI_FEEDBACK_URL=http://127.0.0.1:4765
export GPRSI_FEEDBACK_TOKEN_FILE=/Users/weijiaxin/Documents/pythonwork/gprsi/.gprsi/rsi/2853bea4fcd19793159a.token
export GPRSI_RELEASE_TOKEN_FILE=/Users/weijiaxin/Documents/pythonwork/gprsi/.gprsi/rsi/2853bea4fcd19793159a.read.token
../../.venv/bin/python -B -m travel demo --port 18027 --provider codex --model gpt-6-luna
```

[P2 演示会员一](http://127.0.0.1:18027/demo/1) 可使用“私人委托”提取接驳场景。本机核对出发站原话与本人修订是否相符，反馈端只收到站名存在性、接驳证据和核验结果。若原答正确，应如实采纳，不必纠正。M025 冻结回放与演示环境验收另见 [P2 操作与证据](/Users/weijiaxin/Documents/pythonwork/gprsi/RSI-P2.md)。移除只读变量并重启演示即停用提示下发。

首个场景为“私人委托 → 提取到表单 → 核对并保存”。归因与对照评测在 GPRSI 完成，业务端没有自动发布或改写线上提示词的权限。关闭开关时沿用原表单和 API。多人同行项目不需要登记为 GitHub 工单项目。

## 启动

从 GPRSI 根目录运行 `node dist/cli.js rsi bind --root /绝对路径/xin12306`，记下输出的 `tokenFile` 路径，启动 `npm start`（默认 4765）。只在当前服务进程环境传入文件路径，凭据文件保持本人 0600；不要把令牌给浏览器、模型或提交到仓库。

本机演示在 `frontend/web` 运行 `npm run build-web-prod`，在 `ai/agents` 运行：

```sh
# 本机示例：其他机器以 bind 返回的路径为准。演示用临时库，调用本机已登录的真实模型。
export GPRSI_FEEDBACK_URL=http://127.0.0.1:4765
export GPRSI_FEEDBACK_TOKEN_FILE=/Users/weijiaxin/Documents/pythonwork/gprsi/.gprsi/rsi/2853bea4fcd19793159a.token
../../.venv/bin/python -B -m travel demo --port 18026 --provider codex --model gpt-6-luna
```

访问 [会员一](http://127.0.0.1:18026/demo/1)，打开私人委托，提取后可评分。修改字段时可以指定是理解错误、意愿变化还是新条件。保存后查看 [GPRSI 使用反馈](http://127.0.0.1:4765/#rsi) 的“演示”来源。正确回答直接采纳即可，不会强行触发修复。演示库存和身份是模拟的，关闭演示会销毁其临时业务库。

正式部署在已配置的同行环境先执行 `../../.venv/bin/python -m travel migrate`（新增 `0002_feedback`），然后仅为 `travel api` 提供上述两个变量并重启。模型仍由原来的配置选定。后台发送器运行在 API 的生命周期内，无需给票务服务或独立协商 Worker 配置反馈令牌。移除两项并重启可关闭采集；服务仅支持同机回环。不要将演示启动参数带入正式服务。

## 事件和数据

- [提取和保存](../../../ai/agents/travel/api.py) 使用不同操作号。服务端签发草稿 ID；[表单追踪](../../../frontend/web/src/utils/trips.mjs) 按字段保留来源。保存时按本人、行程、议题与修订复核，拒绝旧草稿或跨成员关联。反馈元数据不进入委托。
- [事务发件箱](../../../ai/agents/travel/feedback.py) 只发送伪名、受限字段和模型/代码版本等；出发站只传有无，不发用户原话、完整表单、引用、票务凭据和会员标识。采取 24 小时草稿关联窗口、7 天业务侧事件保留期；这不代表已送达的 GPRSI 本机副本也会自动删除。
- GPRSI 不在线时先本地保存，恢复后按原事件 ID 重发。发件箱每 3 秒最多取 32 条，短租约 30 秒，失败按 5 秒起退避。缺少事件回执继续重试，拒收的单条隔离。
- 只对[可确定的个人单票硬预算](../../../ai/agents/travel/budget_evidence.py)做自动改进，金额统一用分，零值有效。其他修改、追问、条件模糊等不推成全局规则。保存时没有明确指出理解有误也不会自动立案。
