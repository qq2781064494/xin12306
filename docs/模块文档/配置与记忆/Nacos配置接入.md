# Nacos 配置接入

四个 Java 服务继续使用当前 Boot 3.0.0 / Cloud 2022.0.0 / Alibaba 2022.0.0.0-RC1，通过同一种 bootstrap/shared-configs 机制加载配置，没有在本轮升级这些框架。网关补齐了 config 与 bootstrap 依赖。

`src/main/resources/bootstrap.yml` 由 `tools/generate-spring-bootstrap.py` 按 `config/nacos/manifest.json` 生成，仅保留应用身份、Nacos 引导、配置组引用和发现配置；实际运行值在 Nacos。MyBatis 的结构性约定仍属于代码资源。

服务地址、连接及运行参数请在对应 Nacos Group 中维护。JWT 从 `auth.jwt-secret` 注入 `JwtConfiguration`/网关，内部凭据仍是 `internal.service-key`；Java 工具不再直接读取 JWT_SECRET。所有数据源使用 Hikari，MySQL 驱动与生成器插件共用根 pom 的 `xin.mysql.version`。

**更新已有环境。** 对照[配置与回退表](../../../config/README.md#性能相关配置)逐项检查 BUSINESS 的提交后唤醒、普通入口连接余量及占座短批间隔。Nacos 中未配置的旧服务不会自动采用仓库模板值。`orders.queue.enabled` 决定队列入口，与两处提交后通知无关。已有库使用[增量脚本](../../../backend/scripts/railway_setup.py)检查票务索引，不能通过发布配置替代数据库迁移。

从根目录启动：

```bash
.venv/bin/python tools/middlewarectl start
.venv/bin/python tools/devctl start --services ticketing
```

`backend/scripts/railway_local.py` 仅作旧命令兼容，转给同一个启动器，不再关闭配置中心或临时生成跨服务密钥。IDE/直接 JVM 启动须提供目标服务的 Nacos 引导变量，不能依赖原 `.env.local`。

删除 application/bootstrap 资源后必须执行 **clean 构建**，普通 package 可能将旧 target/classes 中的 application.yml 一起打包。本轮真实联调因此发现旧 Druid type 仍在 JAR 中，已通过 clean 构建消除，而不是把 Druid 依赖重新加回来。

```bash
cd backend
sh mvnw clean package
```

Quartz 默认只在 `xin.scheduler.mode=batch` 注册知识库刷新，独立入口要求 `standalone`；两种方式不可同时启用。轮询间隔、服务地址和受保护凭证路径在 BATCH 配置；实际 Token 的签发/撤销继续由知识库管理。JobDataMap 不接受调用地址、凭证路径或脚本覆盖。

数据导入/增量迁移脚本通过 `nacos_database.py` 读取目标服务连接；生成器使用 `tools/generatorctl 服务名` 准备 0600 的临时配置，只有显式 `--run` 执行代码生成。目录迁移和应用启动不会自动运行 DDL、重建数据库或生成源码。

[配置重构当轮](统一配置与记忆模块重构.md#实施与验证)的 Java package 与 36 项定向测试通过，当时的全量 Maven 测试受 `WeiTest` 启动类识别和 `TestControllerTest` 上下文配置阻断。后续会员测试已调整，另见[隔离联调与验收](../票务MCP/同行票务隔离联调与验收.md#真实模型只读联调)中记录的模块与范围。

当前 Maven 聚合构建还包括 `criteria-processor`。Example 由编译阶段生成，不必启动外部代码生成器。后续全量构建与 216 项测试结果见[回归命令与结果](全项目性能与精简验收.md#回归命令与结果)。
