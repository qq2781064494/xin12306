# 参考项目与数据获取记录

核验日期：2026-12-11。

## 参考代码已下载

| 项目 | 本地目录 | 已查看的入口 |
| --- | --- | --- |
| SAG-Benchmark / SAG2 | `upstream/sag-benchmark/` | `sag2/README.md`、`sag2/scripts/sag2.py` |
| icm-architect | `upstream/icm-architect/` | `SKILL.md`、`references/forms.md`、`references/bundle-from-sources.md` |

固定提交见 [lock.json](lock.json)。两个仓库均保留原目录和许可证，本次未安装或运行它们的模型调用脚本。目录被局部 `.gitignore` 排除，避免向业务仓库混入嵌套 Git 历史。

重新下载时，以仓库的 `ai/` 为工作目录：

```bash
# 以下命令用于尚未存在参考目录的环境。
git clone --depth 1 https://github.com/Zleap-AI/SAG-Benchmark.git knowledge-base/references/upstream/sag-benchmark
git clone --depth 1 https://github.com/RinDig/icm-architect.git knowledge-base/references/upstream/icm-architect
```

浅克隆获取的是当时默认分支；复现本次研究应以 `lock.json` 的提交为准，需要时获取相应提交。

## RailBench-12306

论文 DOI：`10.1145/3845562.3845582`。

通过 Crossref 的 DOI 元数据核实了标题与论文存在性；元数据登记的发表日期为 **2026-07-09**，响应保存在 [railbench-crossref.json](railbench-crossref.json)。这份响应是论文元数据，不是数据集。

本次没有取得可核验的原始问答数据文件，因而未记录“已下载 350 条”等未经文件核对的数量。

附件里以下两个网盘地址可追溯到 GiantMIDI-Piano 钢琴数据集，不能作为 RailBench 来源：

- `https://drive.google.com/drive/folders/1Stz3CAvMoplo79LR5I3onMWRelCugBYS`
- `https://pan.baidu.com/s/16CndE9LC-McY9MfJh6keHg`

对照来源：GiantMIDI-Piano 的 [官方仓库](https://github.com/bytedance/GiantMIDI-Piano)。

## 论文中的 12306FAQ

本次未取得可验证为“64,700 个问题对原版”的文件。附件给出的 Hugging Face 固定版本文件：

```text
https://huggingface.co/datasets/boxin-wbx/test/resolve/7c7240a983c6f14cd76b03d0a15096c4d2076d26/12306.jsonl
```

早期固定地址尝试返回 404，元数据请求也曾返回 503。后续重新联网已取得仓库元数据，提交为 `d2e30a33fa4e72e22a66bc7f20ff74aa21f6c6d0`：语言标为英文，其中名为 `12306.jsonl` 的文件位于 SST-2、SNLI 等对抗实验目录，配置还有 `42.jsonl` 等文件。它不能据文件名被识别为铁路问答集，因此明确排除。实际元数据保存在 [source-audit/hf-boxin-test-metadata.json](../datasets/source-audit/hf-boxin-test-metadata.json)。

## 已准备的替代数据

采用 12306 官方公开 FAQ 页面，实际下载四份完整问答页面：

- 儿童：`https://kyfw.12306.cn/otn/gonggao/children.html`
- 退票：`https://kyfw.12306.cn/otn/gonggao/onlineRefund.html`
- 改签：`https://kyfw.12306.cn/otn/gonggao/windowEndorse.html`
- 实名制：`https://kyfw.12306.cn/otn/gonggao/realNameTicket.html`

以上四页最初生成了 26 条回归种子，仍保存在 `data/`。

后续已将官方 FAQ 全部导航专题独立采集到 `datasets/12306-faq-v1/`：**44 页、265 条原始问答，去重后 263 条**，包括普通境内 235 条与跨境 28 条。完整页面、原文位置、哈希和分类均已保存，答案生成数为 0。详见 [新数据集说明](../datasets/12306-faq-v1/README.md)。

另已核实国家基础学科公共科学数据中心的 115 问中英双语数据及实际 xlsx/docx 文件，但下载需要用户登录；具体步骤见 [手动下载说明](../datasets/manual-download.md)。
