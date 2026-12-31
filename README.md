# xin12306

12306 练习项目，按票务后端、前端和 AI 能力分区维护。

学习项目从[文档首页](docs/README.md)开始，按当前实现追查购票、并发、检索和同行的[源码与验证路线](docs/README.md#按当前代码追一条链路)。按时间读[项目演进总复盘](docs/项目演进总复盘.md)，系统学习看[五卷 68 章目录](docs/逐章目录.md)，查设计、接口、部署和验收记录见[模块文档索引](docs/模块文档/README.md)。

运行配置现统一由 Nacos 管理，所有模块复用一套中间件；Python 使用根目录依赖约束与锁文件，前端使用单一 npm workspace。当前配置、安装和统一启动以 [配置入口](config/README.md) 为准。

[2026-12-30 性能与精简验收](docs/模块文档/配置与记忆/全项目性能与精简验收.md)：后端 Java 主源码减少 50.01%，全项目源码净减少 10.39%。部分热点超过 100 倍，整站端到端未达到。报告包含 [JMeter 并发与回退项](docs/模块文档/配置与记忆/全项目性能与精简验收.md#jmeter-并发与回退项)、各模块数据和回归命令。

```text
xin12306/
|-- docs/                    项目文档与工程复盘
|   |-- README.md            学习路线与全书导航
|   |-- 模块文档/             票务后端、票务 MCP、知识库、同行 Agent、配置与记忆
|   |-- 项目演进总复盘.md     历次设计、失败与改进
|   |-- 逐章目录.md           章节链接与读后练习
|   |-- 复盘工作纸.md         复盘模板和实例
|   |-- 01-项目全景与学习路线/
|   |-- 02-高并发购票系统复盘/
|   |-- 03-知识库与检索系统复盘/
|   |-- 04-多Agent协同系统复盘/
|   `-- 05-系统集成与工程实践/
|-- backend/                 Java 票务工程及配套工具
|   |-- pom.xml              Maven 多模块构建入口
|   |-- common/              公共模块
|   |-- gateway/             网关
|   |-- member/              会员与乘车人
|   |-- business/            车次、余票与订单
|   |-- ticketing-mcp/       独立票务 MCP 入口
|   |-- batch/               定时任务
|   |-- generator/           代码生成器
|   |-- sql/                 数据库与迁移脚本
|   |-- http/                HTTP 验证请求
|   `-- load-tests/          压测脚本与配置，历史结果归入 results/
|-- frontend/
|   |-- admin/               管理端 Vue 应用
|   `-- web/                 用户端 Vue 应用
|-- ai/
|   |-- knowledge-base/      来源、知识加工、检索与评测
|   |-- agents/              多人协同出行 API、Worker 和离线回放
|   `-- memo/                独立个人记忆服务
`-- references/
    `-- train/               原始教学参考项目
```

Java 后端负责票务业务和业务数据；同行 Agent 通过票务 MCP 查票和复核，独立维护行程、承诺和后台任务。个人记忆归 Memo，知识检索归 KB，三个 MCP 分别授权。

## 开发入口

| 内容 | 说明 |
| --- | --- |
| Java 编译、服务启动与数据库初始化 | [backend/README.md](backend/README.md) |
| 票务 MCP 的工具、授权、启动与测试 | [12306 票务 MCP 接入与测试](docs/模块文档/票务MCP/12306票务MCP接入与测试.md) |
| 前端开发与构建 | [frontend/README.md](frontend/README.md) |
| AI 分区与模块边界 | [ai/README.md](ai/README.md) |
| 知识库运行与验证 | [ai/knowledge-base/README.md](ai/knowledge-base/README.md) |
| 多人同行 Agent、本地演示与测试 | [ai/agents/README.md](ai/agents/README.md) |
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
