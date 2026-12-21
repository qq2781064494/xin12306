# 数据集准备结果

本地版本日期：2026-12-11。

本目录是早期 26 条回归种子集。已新增独立的 **263 条官方 FAQ 数据集**，请优先查看 [新数据集入口](../datasets/README.md)。两份数据不混算，自编测试问题也不计入官方问答数量。

## 实际文件

| 数据 | 数量 | 文件 | 性质 |
| --- | ---: | --- | --- |
| 官方 FAQ 页面 | 4 | `raw/web/12306-children.html` 等 | 实际下载快照，有 SHA-256 |
| 官方原始 FAQ | 26 | [official_faq.jsonl](processed/official_faq.jsonl) | HTML 可见问答原文抽取，未用模型生成答案 |
| 完整答案证据块 | 26 | [evidence_chunks.jsonl](processed/evidence_chunks.jsonl) | MVP 一条 FAQ 对应一个完整块，保留例外条件 |
| 候选知识链接 | 10 | [knowledge_links.jsonl](processed/knowledge_links.jsonl) | 本项目人工整理，非官方声明 |
| 开发问题 | 24 | [dev.jsonl](evaluation/dev.jsonl) | 本项目编写 |
| 测试问题 | 16 | [test.jsonl](evaluation/test.jsonl) | 本项目编写，非独立第三方评测 |
| 人工复核标记 | 10 条 FAQ | [annotations.json](annotations.json) | 费用、支付及纸质报销凭证等流程 |

26 条 FAQ 分布：儿童 4 条、互联网退票 7 条、改签 11 条、实名制 4 条。

40 个评估场景：事实问答 16、多跳证据 6、澄清/上下文 6、实时工具 6、未覆盖范围 4、错误前提与编造要求 2。问题包含 `expected_action`、`expected_faq_ids`、`key_points`，部分还含上下文或缺失字段。

## 数据身份

- 事实语料名：`xin12306-official-faq-seed-v0.1`。
- 测试语料名：`xin12306-service-eval-seed-v0.1`。
- 它们不是 RailBench-12306，也不是论文中的原版 12306FAQ。
- 所有事实条目和测试标签均待铁路业务人员复核；当前正式发布条目为 0。

## 使用方式

检索索引只读取 `processed/evidence_chunks.jsonl` 以及知识笔记。开发集用于调整规则，测试集用于冻结规则后的回归。两份评估文件的参考要点和预期动作不得放入检索索引、扩展词或评分器输入。

开发/测试按场景 `group` 固定分组，同组问题不会跨分组。两组可以共享真实事实来源，这是检索任务的预期设置，不代表训练和测试在知识主题上完全隔离。当前测试问题由本项目编写，不用于声称论文级泛化效果。

来源只有抓取日期，无法确认所有规则的完整历史生效区间。金额计算、电子发票、跨境票、误购优惠、停运、学生票及候补规则均未完整覆盖；不能通过推测补齐。

网页可公开访问不等于已取得开放再分发许可；如要将原始网页语料对外发布，需另行核实权利条件。两个参考代码仓库的 MIT 许可证不覆盖这些网页内容。

## 校验

`sources.json` 保存原始快照的 SHA-256。`manifest.json` 保存输入和生成文件哈希。从仓库的 `ai/` 目录运行：

```bash
python3 knowledge-base/scripts/prepare_data.py check
```

通过仅表明来源文件、抽取及引用一致，不表明所有 FAQ 已核实为现行政策。
