# 项目维护约定

- 写代码时需要加上注释，说明关键逻辑和不明显的路径约定。
- `backend/` 维护 Java 票务工程、SQL、HTTP 验证与压测；Maven 工作目录为 `backend/`。
- `frontend/` 维护管理端和用户端，分别进入对应应用运行 npm 命令。
- `ai/knowledge-base/` 维护知识库，修改前阅读该目录的 `AGENTS.md`。
- `ai/agents/` 预留未来 Agent；通过业务接口和知识库入口集成。
- `references/train/` 是教学参考项目，不能用其中的 `com.jiawa.train` 包名覆盖当前工程。
- 设计、接入与验收文档统一放根目录 `docs/模块文档/`，按票务后端、票务MCP、知识库、同行Agent、配置与记忆分区，并更新该目录的 README。学习复盘保留在 `docs/` 下的五卷目录；模块 README、操作契约及原始测试结果就近维护。
