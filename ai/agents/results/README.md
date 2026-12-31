# 评测与联调结果索引

本目录只保存结果、原始预测及源码快照。执行入口在`../benchmark/`、`../tests/`和`../../../backend/scripts/`。旧结果与首次失败不覆盖，不通过重命名抹去版本和来源；业务模块不读取本目录。

[联合求解性能原始数据](joint-search-performance.json)单列在模型冻结批次之外，见[七组压力场景与等价核对](../../../docs/模块文档/同行Agent/联合求解性能与等价验证.md)。

[同段复核计时](paired-quote-latency-20261230.json)含六组双人规划和两项受控故障回归，详见[复测说明](../../../docs/模块文档/同行Agent/同行规划与复核性能复测.md#同段查票与核价共用只读会话)。

## 当前冻结版本

最终v21工作流为`953a48d75b35884fde939ffd23abb437da6079aa348899e8caa1fc919a0449ba`。真实模型固定Codex CLI 0.162.0、gpt-6-luna、medium；319题含115单轮、15完整模型故事、189确定性。完整评分317/319、原答97/115/程序后113/115；18项工程门槛通过，两项语义失败保留。见[最终报告](../../../docs/模块文档/同行Agent/多人出行最终交付报告.md)与[逐项审阅](../../../docs/模块文档/同行Agent/多人出行最终交付报告.md#功能与边界)。

| 文件 | 说明 |
| --- | --- |
| [完整评分](luna-final-v21-entire.json) | 覆盖齐全、单一当前版本，M012/M025保留失败，严格评分退出1 |
| [18项门槛审计](goal-v21-machine-audit-first.json) | 原目标比例及安全/恢复门槛通过，原答、程序修正和未测分开 |
| [源码/验证冻结](candidate-v21-freeze.json) | 当前源码与测试快照SHA-256、前端构建、正式用量及剩余失败 |
| `luna-final-v21-{dev,test,holdout}-single.jsonl` | 三划分单轮首答，一题一次，无重试；真实用量与指纹 |
| `luna-final-v21-{dev,test,holdout}-stories.jsonl` | 三划分复杂故事，正式API、Worker和模型，身份/票务模拟 |
| [确定性与离线故事](bank-v21-zero-budget-offline.json) | 189确定性通过、15脚本故事通过，模型调用0 |
| [定向协商回归](luna-v20-partial-condition-round-regression.jsonl) | E012部分出票后，模型第二轮选择收件人；已有留出题的回归 |
| [Worker工具选择](luna-v20-worker-tool-selection-first.json) | 真实模型5次，选择与实际查询范围、持久化对应；票务模拟，不是新留出题 |
| [实际项目闭环](isolated-final-v21-luna-drop-first.json) | Java/三套MCP/真实模型，提交丢回包后原号出票，临时合成库存 |
| [25天进程回放](campaign-final-v21-mysql.json) | 独立API、双Worker、临时MySQL、真实进程故障，业务时钟和票务模拟 |
| [同事实重规划](replanning-final-v21-independent.json) | 独立校验硬约束、已购事实与查询账本，非模型成绩 |
| [独立Agent包](independent-package-final-v21.json) | 没有Java/Memo/KB源码的临时目录，40项核心验证 |
| [新版真实模型页面](browser-demo-v21-observations.json) | 零预算、本人解除、双人反提与移动页面，演示库存，非正式采集分母 |

## 历史及失败

| 版本 | 保留的事实 |
| --- | --- |
| v15 | 第一次冻结完整采集和首次模型留出；后续同题不能重新称独立留出 |
| v16 | 过宽的保留旧车规则压制合法反提，候选失效；绿色报告不用于验收 |
| v17 | 完整回归；补充8题中F007与旧输入重复，仅7个新输入。F004失败保留 |
| v18 | [首次机器审计](goal-v18-machine-audit-first.json)未通过：模型把货币填成分钟，程序未剔除额外字段 |
| v19 | [完整模型回归](candidate-v19-freeze.json)业务15/15，但E012由程序代选收件人，模型目标失败 |
| v20 | [完整回归封存](candidate-v20-freeze.json)317/319；E003严格原答目标仍失败。随后新输入首测18/20、硬字段37/40，发现零预算值域缺口，继续修复而未宣布完成 |

[冻结新输入首测](luna-v20-frozen-language-first.jsonl)20题只采一次；[v21同答回放](luna-v21-zero-budget-same-response-replay.json)新增模型0次，19/20、硬字段39/40，U012仍失败。题面和答案摘要未改，两种来源不能合并成一次新模型验收。

`same-response-replay`、`offline`表示读取旧答或执行固定脚本，新模型调用0；`historical`不能通过当前冻结版本的严格来源检查。`RUNNER_ERROR`是运行器错误，不能换成模型失败或成功。

`browser-*-session.json`的`passed: null`表示人工页面会话，不代表自动验收；对应`observations`记录实际操作和观察。首次Origin 403、授权到期、404预期错误、归档元数据启动失败均保留。[用户端说明](../../../docs/模块文档/同行Agent/多人出行用户端验收记录.md)区分真实Java服务、演示库存、固定模型原答回放与新模型调用。

`candidate-*-source.tar.gz`封存运行时及评分代码，工作流指纹不含个人配置、结果或题目答案。模型原始正确、程序修正、阻断和本人澄清分别统计；严格原答目标未通过时不得改记模型成功。
