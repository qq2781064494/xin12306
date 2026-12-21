# xin12306 官方 FAQ 数据集 v1

采集日期：2026-12-11。数据集标识：`xin12306-official-faq-v1`。

## 已完成

从 12306 官方 FAQ 左侧导航发现并实际下载 **44 个专题页面**，抽取 **265 条问答**，合并 2 条完全相同的问答后，保留 **263 条**。

- 263 条答案均为官方网页可见文本抽取，生成答案数为 **0**。
- 普通境内范围 235 条；广深港跨境范围 28 条，保留独立标签。
- 覆盖 11 个大类，44 个专题均成功抽取，无失败页面。
- 每条保留问题、答案、分类、来源网址、快照文件、来源 SHA-256 和原文行号。
- 同一问题但答案不同的记录保留并标记 `potential_answer_variants`，不会擅自合并。

## 文件

| 文件 | 用途 |
| --- | --- |
| [faq.jsonl](faq.jsonl) | 263 条结构化问答，每行一个 JSON 对象 |
| [faq.md](faq.md) | 全部问答的可读版本 |
| [sources.json](sources.json) | 页面来源与抽取数量 |
| [acquisition.json](acquisition.json) | 下载记录、URL 和原始文件哈希 |
| [manifest.json](manifest.json) | 数量、分类分布、生成文件哈希及校验结果 |
| `raw/` | 44 份实际下载的 HTML 快照 |

完整压缩包为本目录旁的 `12306-faq-v1.zip`，校验值保存在 `12306-faq-v1.zip.sha256`。

## 分类分布

| 类别 | 问答数 |
| --- | ---: |
| 互联网售票 | 62 |
| 购票 | 41 |
| 特殊旅客服务 | 36 |
| 广深港跨境列车 | 28 |
| 携带品和行李 | 19 |
| 车票 | 14 |
| 改签 | 14 |
| 特殊情况 | 14 |
| 退票 | 13 |
| 客运服务 | 12 |
| 进站乘车 | 10 |
| 合计 | 263 |

## 字段

`id`、`question`、`answer`、`scope`、`topic`、`category`、`sources`、`answer_sha256`、`retrieved_at`、`effective_from`、`effective_to`、`review_status`、`content_group`、`potential_answer_variants`。

`sources` 是列表。去重后的同一问答可能出现在多个页面，每个来源都保留。`answer_html_line` 是原始 HTML 中答案开始的行号，不是文本字节偏移。

## 处理规则

1. 只取 `q-list` 中可见的问答，不取菜单、脚本及已注释旧条款。
2. 同时支持编号问题和无编号的单问题页面。
3. 规范化布局空白，保留句子、否定、例外与表格单元格边界。
4. 只合并同一范围内、问题和答案均完全相同的记录。
5. 不生成相似问法，不以重复改写扩大真实问答数量。

这是自行采集的官方来源语料，**不是 RailBench-12306，也不是研究论文中的 64,700 问题对**。它是知识语料，不是已标注的独立评测基准。抓取日期不代表政策生效日期，历史适用期未知时保留 null；内容仍需政策业务复核。网页公开访问不等于已经确认开放再分发许可。

## 重建与检查

在 xin12306 仓库的 `ai/` 目录执行：

```bash
# 已下载快照可离线重建和校验。
python3 knowledge-base/scripts/collect_official_faq.py build
python3 knowledge-base/scripts/collect_official_faq.py check

# 生成包含原始页面、JSONL、可读问答和来源清单的压缩包。
python3 knowledge-base/scripts/collect_official_faq.py package

# 需要重新联网采集时执行；缓存默认复用，--refresh 会重新下载。
python3 knowledge-base/scripts/collect_official_faq.py download
```

新语料保存在独立目录中。原 `data/` 下的 26 条种子集与 40 个自编测试场景保留其原身份，未混算为新增官方问答。
