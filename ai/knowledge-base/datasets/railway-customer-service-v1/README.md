# 12306 客服知识与场景问答数据集

版本：v1；冻结日期：2026-12-11。

## 规模与身份

本数据集只包含客服业务依据、站点信息以及有来源的派生问答。历史车次、按日期重复的车次明细和旧版法规档案不在本包中，也不是构建依赖。

| 层次 | 数量 | 性质 |
| --- | ---: | --- |
| 官方 FAQ | 263 | 44 个官方专题页面的原文问答 |
| 运输规程条文 | 115 | 所保存的声明自 2026-06-01 施行的国铁旅客运输规程版本 |
| 站点记录 | 3,423 | 官方站表中的站名、电报码、拼音等字段 |
| 来源记录合计 | 3,801 | 不等于 3,801 条互不重叠的业务规则 |
| 来源属性问答 | 21,452 | 从上述字段、FAQ 和条文生成的问题 |
| 多证据组合问答 | 65,935 | 同范围、同业务大类的 2～3 个 FAQ 组合 |
| 规则模拟场景 | 43,008 | 儿童票与行李规格的明确条件模拟 |
| 派生问答合计 | 130,395 | 不等于 130,395 条独立铁路规定，也不是原始用户对话 |
| 历史车次明细 | 0 | 排除 |

原始来源与生成数据分开计数。所有问答都有 `origin` 和 `evidence_ids`，可回溯到事实记录和官方页面快照。未将模板题冒充 RailBench 或论文中的原版 64,700 问题对。

## 文件入口

| 文件 | 用途 |
| --- | --- |
| [corpus.jsonl](corpus.jsonl) | 3,801 条原始依据记录，适合构建检索索引 |
| [qa/train.jsonl](qa/train.jsonl) | 103,573 条训练场景 |
| [qa/dev.jsonl](qa/dev.jsonl) | 13,039 条开发场景 |
| [qa/test.jsonl](qa/test.jsonl) | 13,783 条测试场景 |
| [structured/official_faq.jsonl](structured/official_faq.jsonl) | 263 条官方 FAQ |
| [structured/policy_passages.jsonl](structured/policy_passages.jsonl) | 115 条规程原文与位置 |
| [structured/stations.jsonl](structured/stations.jsonl) | 3,423 条站表实体 |
| [sources.json](sources.json) | 47 份原始来源文件、网址和哈希 |
| `raw/` | 实际下载的页面及数据文件 |
| `documents/` | 规程规范化全文及文档索引 |
| [manifest.json](manifest.json) | 数量、来源类型、分组及生成文件哈希 |
| [quality.json](quality.json) | 全量校验结果 |

旁边的 `railway-customer-service-v1.zip` 是完整可携带数据包，附带 `.zip.sha256`。

## 生成与校验规则

- 原文保留来源版本，不自动把抓取日期认定为政策生效日期。
- 组合问答只组合相同范围和业务大类，答案保留各自问题与原文，避免混用境内和跨境条件。
- 规则模拟保留全部参数和预期计算结果，使用明确的来源条文，数量单列。
- 同一场景的变体进入同一分区；各分区共享知识来源，不是来源完全隔离的独立评测。
- 校验检查全部原始文件哈希、全部问答引用、问题唯一性、场景分组、组合答案和模拟规则结果。
- 技术校验不等于政策业务审核；数据状态仍为待业务审核。FAQ 与规程的版本差异应在正式发布前处理。

公开页面可访问不代表已经确认开放再分发许可，来源权利信息需在对外发布前单独核实。

## 重建

在仓库的 `ai/` 目录运行：

```bash
# 首次准备时采集官方FAQ；已有263条FAQ快照可直接复用。
python3 knowledge-base/scripts/collect_official_faq.py download
python3 knowledge-base/scripts/collect_official_faq.py build

# 默认仅采集站表和所引用规程，不采集历史车次。
python3 knowledge-base/scripts/railway_large_sources.py download

# 建立客服主库、全量校验或打包。
python3 knowledge-base/scripts/build_customer_kb.py build
python3 knowledge-base/scripts/build_customer_kb.py check
python3 knowledge-base/scripts/build_customer_kb.py package
```

验证现成压缩包只需解压后执行 `build_customer_kb.py check --output 解压目录`，不需要历史车次文件或联网。
