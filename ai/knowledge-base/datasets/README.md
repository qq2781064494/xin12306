# 12306 数据集入口

核验日期：2026-12-11。本轮只准备数据，不扩展检索功能。

**主数据集已更新为客服专用包**：[railway-customer-service-v1](railway-customer-service-v1/README.md)。
包含 263 条官方 FAQ、115 条所引用规程条文、3,423 条站点记录，以及单独标注的 130,395 条派生问答。历史车次记录为 0，默认构建不依赖历史车次文件。

| 数据 | 状态 | 文件/入口 |
| --- | --- | --- |
| 客服知识与场景问答 v1 | 主数据集，3,801 条来源记录和 130,395 条派生问答 | [说明](railway-customer-service-v1/README.md)、[语料](railway-customer-service-v1/corpus.jsonl)、[清单](railway-customer-service-v1/manifest.json) |
| 自行采集的官方 FAQ v1 | 已下载整理，263 条真实问答，44 份原始页面 | [说明](12306-faq-v1/README.md)、[JSONL](12306-faq-v1/faq.jsonl)、[可读版](12306-faq-v1/faq.md) |
| 中英双语铁路客服数据 | 用户反馈登录后仍无法下载，未取得文件，排除为主库依赖 | [获取记录](manual-download.md) |
| RailBench-12306 原版 | 论文 DOI 已核实，本次仍未取得原始基准文件 | [获取记录](../references/acquisition.md) |
| 研究论文中的 64,700 问题对 | 未取得可验证的原版文件 | 不以自建问答冒充 |
| `boxin-wbx/test` 中的 `12306.jsonl` | 排除：英文对抗实验目录下的文件，不能据文件名当成铁路语料 | [实际仓库元数据](source-audit/hf-boxin-test-metadata.json) |

主压缩包为 `railway-customer-service-v1.zip`。`12306-faq-v1.zip` 保留为 FAQ 子集来源包。

原 `data/` 中 26 条问答只是早期回归种子。263 条新语料没有混入自编测试问题或英文对抗样本，答案未通过模型生成。
