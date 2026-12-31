# Memo 向量化与分块复测

2026-12-30。比较 `5bbb22c` 与本轮实现，使用本机 HTTP 回环和固定合成向量。128 个分块从 1,338.978 ms 降至默认模式 79.859 ms（16.77 倍），服务支持批量输入时，128 条一批为 15.950 ms（83.95 倍）。这是**分块和向量化客户端**的对照，没有计入真实模型推理、数据库提交、Milvus 或 BM25 实际写入，不能当作完整索引构建、在线检索或整站提速。

## 结果

每格为三个独立进程各自的中位数再取中位数，单位 ms。批量大小是单次 HTTP 发送上限，单个分块仍使用字符串。

| 分块数 | 原版 | 新版默认 1 | 每批 32 | 每批 128 | 单次任务请求数（原 / 默认 / 32 / 128） |
|---:|---:|---:|---:|---:|---:|
| 1 | 10.490 | 1.218 | 1.249 | 1.235 | 1 / 1 / 1 / 1 |
| 16 | 167.211 | 10.413 | 2.713 | 2.751 | 16 / 16 / 1 / 1 |
| 128 | 1,338.978 | 79.859 | 16.341 | 15.950 | 128 / 128 / 4 / 1 |

[原始数据](../../../ai/memo/results/embedding-20261230.json)保留全部 12 个进程的计时。每个进程按 1、16、128 个分块各预热一次，再各测 7 次，正式样本 252 次。输入块 500 字，回环服务为每条返回 1,024 个数字，按批内编号逆序排列，第一维标记全局块号。每次在计时外核对分块序号、向量位置、维度、返回的模型名、BM25 和 Milvus 收到的文档。初测仍使用普通 JSON 解码时，三种新版配置对 128 个块的中位数分别为 82.284 / 18.715 / 17.594 ms；切换到 Pydantic 一次解码校验后重跑整组。运行时间包括回环服务构造响应。

## 行为和配置

[向量索引](../../../ai/memo/app/memo/vector_index.py)每批只创建一个 HTTP 客户端，批内顺序发送，清除返回的 Cookie，结束即关闭连接。仅显式的 localhost、127.0.0.1、::1 明文 HTTP 使用直连和空信任库；不跳过证书、主机名校验，HTTPS 和其他地址保持原验证与环境配置。单条查询也经过同一套响应校验。

[配置](../../../ai/memo/app/core/config.py)通过 `MEMO/runtime.yaml` 的 `memo.settings` 读取。未配置或设为 1 保留原有逐条字符串输入。支持数组和从零开始的逐条 index 后，按后端允许的输入长度与显存容量选值，例如：

```yaml
memo.settings:
  EMBEDDING_BATCH_SIZE: 32
```

把这一项加到已有映射下。取值 1–128，不调整已有服务地址和凭据。批量不支持时设回 1 并重启相关进程。没有向现有 Nacos 写配置，也没有向真实模型发送数据。

批量响应在每个子批按 index 还原，单条兼容缺省 index。数量不符、编号重复或越界、空向量、非数字或非有限值、混合维度或不同模型都会在写 Milvus 及关键词索引前失败。不在失败后隐式重发请求。此前由 Worker 单独提交的 SQL 分块不会被回滚；两个独立索引后续写入也不是跨库原子事务。

## 精简和复现

从首个语义层文档构造函数（新版含共享 _stable_document）至 _upsert_keyword_documents 之前，175 → 75 行，减少 57.1%。整个 vector_index.py 从 388 降到 304 行。[专项测试](../../../ai/memo/tests/test_embedding_batches.py)覆盖乱序、尾批、单次请求异常、模型或维度变化、无效数字、两种索引写入边界、持久化行和配置范围。另在同一解释器比较 700 组原文、摘要和语义层文档，覆盖空值、499/500/501 字、长文本、不同角色及手工指定块序，所有字段一致。

在仓库根目录运行[基准](../../../ai/memo/scripts/benchmark_embedding.py)。只绑定本机随机端口，使用合成内容和临时响应，输出不可覆盖：

```sh
work=$(mktemp -d)
git archive 5bbb22c ai/memo/app config/fixtures/memo.yaml | tar -xf - -C "$work"
bench=ai/memo/scripts/benchmark_embedding.py
.venv/bin/python "$bench" "$work/ai/memo" "$work/old.json"
.venv/bin/python "$bench" ai/memo "$work/current.json"
.venv/bin/python "$bench" ai/memo "$work/b32.json" --batch 32
.venv/bin/python "$bench" ai/memo "$work/b128.json" --batch 128
```

在 `ai/memo/` 下执行 `RUN_REAL_E2E_TEST=0 ../../.venv/bin/python -m pytest -q -rs`，378 项通过，真实模型回放按原配置跳过 1 项。
