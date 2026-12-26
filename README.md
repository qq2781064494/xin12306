# xin12306

12306 练习项目，按票务后端、前端和 AI 能力分区维护。

运行配置现统一由 Nacos 管理，所有模块复用一套中间件；Python 使用根目录依赖约束与锁文件，前端使用单一 npm workspace。当前配置、安装和统一启动以 [配置入口](config/README.md) 为准；memo 已迁入 [ai/memo](ai/memo/README.md)，供未来 Agent 使用。

```text
xin12306/
|-- backend/                 Java 票务工程及配套工具
|   |-- pom.xml              Maven 多模块构建入口
|   |-- common/              公共模块
|   |-- gateway/             网关
|   |-- member/              会员与乘车人
|   |-- business/            车次、余票与订单
|   |-- batch/               定时任务
|   |-- generator/           代码生成器
|   |-- sql/                 数据库与迁移脚本
|   |-- http/                HTTP 验证请求
|   |-- load-tests/          压测脚本与配置，历史结果归入 results/
|   `-- docs/                Java 架构与技术说明
|-- frontend/
|   |-- admin/               管理端 Vue 应用
|   `-- web/                 用户端 Vue 应用
|-- ai/
|   |-- knowledge-base/      来源、知识加工、检索与评测
|   |-- agents/              未来 Agent 的实现位置，目前仅预留说明
|   `-- docs/                知识库方案与检索实验记录
`-- references/
    `-- train/               原始教学参考项目
```

Java 后端负责票务业务和业务数据；知识库负责可追溯的知识与检索；未来 Agent 负责会话、任务编排及工具调用。Agent 通过后端接口访问实时业务，通过知识库入口检索规则和来源。

## 开发入口

| 内容 | 说明 |
| --- | --- |
| Java 编译、服务启动与数据库初始化 | [backend/README.md](backend/README.md) |
| 前端开发与构建 | [frontend/README.md](frontend/README.md) |
| AI 分区与模块边界 | [ai/README.md](ai/README.md) |
| 知识库运行与验证 | [ai/knowledge-base/README.md](ai/knowledge-base/README.md) |
| Agent 预留目录 | [ai/agents/README.md](ai/agents/README.md) |
| 教学参考项目 | [references/README.md](references/README.md) |

从仓库根目录编译 Java：

```bash
cd backend
sh mvnw -DskipTests package
```

从仓库根目录查看知识库状态：

```bash
python3 ai/knowledge-base/kb.py status
```

IntelliJ IDEA 请导入或重新关联 `backend/pom.xml`。Java 子模块仍使用 `com.wei.xin12306` 包名，前端分别使用自己的 `package.json`，AI 分区不参与 Maven 构建。
