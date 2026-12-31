# demo

`memo` 的本地可观察演示台。

## 启动方式

Demo 用 Streamable HTTP 调用受信内部服务。先按[统一配置说明](../../../config/README.md)安装根目录依赖、准备 Nacos 引导并核对数据库迁移状态，再在仓库根目录启动：

```sh
.venv/bin/python tools/devctl start --services memo
```

另开终端进入 `ai/memo/`：

```sh
../../.venv/bin/python -m streamlit run demo/streamlit_app.py
```

[Demo 客户端](streamlit_app.py)读取 Settings 中的完整 MCP 地址，模板值为 `http://127.0.0.1:8012/mcp`。独立的会员只读端不提供对话前后处理。若需要观察后台提取，确认可恢复旧任务后从根目录执行 `.venv/bin/python tools/devctl start --services memo-worker`。详见[排障手册](../OPERATIONS_RUNBOOK.md)。

## 页面说明

- 左侧是聊天与测试样例
- 右侧是 LangGraph state、Recall 命中、最终注入、后台任务、流水线状态和数据库快照
- 页面优先展示真实数据库里的状态，不只展示内存里的临时值
