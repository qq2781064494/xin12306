# 数据准备契约

## 输入

- `sources.json`、`annotations.json`、`benchmark-cases.json`。
- `raw/web/` 中来源清单指向的四份 FAQ 快照。

## 处理

从仓库的 `ai/` 目录运行 `python3 knowledge-base/scripts/prepare_data.py build`。
仅抽取官方页面 `q-list` 内的编号问答；保留可见文字、否定和例外，排除导航、脚本和注释。
一条完整 FAQ 暂不切碎。人工链接、评估标签不写入来源原文。

## 输出

- `processed/official_faq.jsonl`、`processed/evidence_chunks.jsonl`。
- `processed/knowledge_links.jsonl`、`processed/faq-preview.md`。
- `evaluation/dev.jsonl`、`evaluation/test.jsonl`。
- `manifest.json`。

## 检查

运行构建后再运行 `python3 knowledge-base/scripts/prepare_data.py check`。
快照哈希、问题数量、唯一 ID、目标引用、场景分组及生成文件字节必须一致。
网页只有 JavaScript 空壳时不能当作可用问答来源；已下载的 `12306-refund-change.html` 不在来源清单中，也不参与语料生成。
