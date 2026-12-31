# Java 票务工程

当前配置和启动已统一到 [Nacos 配置入口](../config/README.md) 与 [Java 接入说明](../docs/模块文档/配置与记忆/Nacos配置接入.md)。`.env.local` 仅保留为本机一次迁移备份；旧的逐终端导出和随机密钥启动方式不再生效。使用根目录 `.venv/bin/python tools/devctl start --services ticketing` 启动，数据库初始化仍需单独执行。

基于 Spring Boot 3、Spring Cloud Alibaba 和 MyBatis 的 Java 多模块工程。除标注为仓库根目录的启动器命令外，本文以 `backend/` 为工作目录；从仓库根目录先执行 `cd backend`。

当前项目使用 `com.wei.xin12306` 包名。[本地参考项目](../references/README.md) 使用 `com.jiawa.train` 包名，仅用于对照。两套 Vue 前端位于 [frontend/](../frontend/README.md)，知识库、Memo 和同行 Agent 位于 [ai/](../ai/README.md)。

独立 Agent 票务入口位于 `ticketing-mcp/`，19 个工具根据开关和委托范围按需开放，默认不开新购写入。见 [MCP 接入与测试](../docs/模块文档/票务MCP/12306票务MCP接入与测试.md)、[订单与挑战](../docs/模块文档/票务MCP/同行购票意图与原单核验.md) 和 [隔离联调](../docs/模块文档/票务MCP/同行票务隔离联调与验收.md)。

## 本地依赖

服务依赖 MySQL、Redis、Nacos 和 RocketMQ。按[中间件说明](../infra/README.md)复用已有实例。连接、引导身份和内部调用权限见[Java 配置接入](../docs/模块文档/配置与记忆/Nacos配置接入.md)。不要重复执行旧的环境变量迁移。

## 初始化数据库

以下建表 SQL 只用于新建的空白开发库。已有库直接看[固定运行图与增量迁移](#固定真实运行图)。基础脚本含清表语句，建完空库后仍须检查增量表和索引，不能只导三份基础表就启动购票。

```sql
CREATE DATABASE IF NOT EXISTS train12306_member DEFAULT CHARACTER SET utf8mb4;
CREATE DATABASE IF NOT EXISTS train12306_business DEFAULT CHARACTER SET utf8mb4;
CREATE DATABASE IF NOT EXISTS train12306_batch DEFAULT CHARACTER SET utf8mb4;
```

```bash
mysql -uroot train12306_member < sql/member.sql
mysql -uroot train12306_business < sql/business.sql
mysql -uroot train12306_batch < sql/batch.sql
```

导入基础表后，按下一节运行 `railway_setup.py` 以补齐受理、出票、分片与查询索引等依赖。已有库如缺少硬座、无座表，按 [CSA 迁移](../docs/模块文档/票务后端/CSA中转查询.md#数据库升级)单独升级；启用同行意图还须核对[业务操作表](sql/migrations/20261226-business-booking-operation.sql)。不要重复执行已存在的 ALTER。

可选的 `sql/demo-data.sql` 仅供空白演示库导入 G1001 等模板。构建、启动并确认日批状态后，如需手工核对特定始发日，可在管理端生成模板座位并用“每日车次”补跑。详情见[任务与已有运行保护](../docs/模块文档/票务后端/固定运行图接入说明.md#每日生成)。

## 固定真实运行图

已提供3,423条真实车站和500趟真实车次的完整时刻样本，其中16趟跨夜。
按固定模板每天重复生成，车厢、库存和票价由项目模拟。
迁移、导入、启动和跨天日期约定见 [固定运行图接入说明](../docs/模块文档/票务后端/固定运行图接入说明.md)。

已有本机数据库先执行增量迁移与导入，不要重新运行完整建表脚本：

```bash
../.venv/bin/python scripts/railway_setup.py
../.venv/bin/python scripts/railway_data.py import
```

Business启动和每日00:10会补齐15天乘车窗口，包含跨夜所需的更早始发实例。
已有每日实例直接保留，重复生成不会清空已售库存。
管理端“业务管理 → 每日车次”展示日批进度、执行记录和下次执行时间，并提供“立即补跑”。
以后在基础数据中录入车次和经停时刻即可参加日批，未配置编组时自动建立模拟车厢。

## 编译与启动

```bash
sh mvnw clean package
```

使用 JDK 17。单测某模块时使用 `-pl business -am` 一并构建依赖。实体上标有 `@QueryColumn` 的字段由 [criteria-processor](criteria-processor/) 在编译时生成原包名的 `*Example`，产物位于各模块 `target/generated-sources/annotations/`，无需连接数据库。IDE 导入父 POM 并启用注解处理；修改查询列应核对 Mapper 和注解，不能直接编辑生成目录。见[回归命令及结果](../docs/模块文档/配置与记忆/全项目性能与精简验收.md#回归命令与结果)。

非空写入由 common 的 WriteLanguageDriver 在解析 Mapper 时按列清单展开，日批固定批写复用绑定模板，维护规则见[映射与绑定复测](../docs/模块文档/票务后端/映射精简与绑定复测.md)。

编译后回到仓库根目录。按[统一启动说明](../config/README.md#启动)启动 `ticketing` 组，确认 Member、Business、Batch 和 Gateway 各自就绪。`ticketing-mcp` 另行启停。

## 前端

前端共用一个 npm workspace，安装步骤见[前端入口](../frontend/README.md)。地址投影与开发代理见[配置与部署](../docs/05-系统集成与工程实践/07-配置与部署.md)。任务页 404、无限加载及 Batch 漏启动的复盘见[任务管理故障记录](../docs/模块文档/票务后端/任务管理故障修复.md)。

## 配套目录

- [查票接口与索引复测](../docs/模块文档/票务后端/查票接口与索引复测.md)：现有库通过上面的增量升级脚本引入查票索引；实测缩短筛选时间，也会增加整日导入成本。
- [余票分页与深页复测](../docs/模块文档/票务后端/余票分页与深页复测.md)：宽结果集先定位票号，再读取本页实时库存。此次改动不需要额外迁移。
- [列表映射与座位销售图复测](../docs/模块文档/票务后端/列表映射与座位销售图复测.md)：分页、会员隔离、管理端单行写入与 20 线程 JMeter 并发读，无需迁移。
- [排队查询与乘客归属](../docs/模块文档/票务后端/排队查询与乘客归属复测.md)和[占座事务](../docs/模块文档/票务后端/占座事务性能复测.md)：排队查询兼容原索引；增量脚本为 `order_runnable` 追加入队时间，保留原有恢复扫描顺序。页面轮询见[购票等待复测](../docs/模块文档/票务后端/购票等待性能复测.md)。
- [日批重跑](../docs/模块文档/票务后端/日批性能复测.md)和[失败补偿](../docs/模块文档/票务后端/出票路径性能复测.md)：事务、并发与独立复现步骤。
- [网关购票与出票联调](../docs/模块文档/票务后端/网关购票与出票联调.md)：新建隔离栈执行 52 笔普通与先入队订单、核对库存和回执。另见[准入额度分页](../docs/模块文档/票务后端/准入额度分页复测.md)、[会员出票](../docs/模块文档/票务后端/会员出票性能复测.md)。
- [并发购票与唤醒复测](../docs/模块文档/票务后端/并发购票与唤醒复测.md)：`benchmark_order_pipeline.py --stages --waves 5` 在临时空库记录订单、待办、回执与确认时刻，校验 148 笔模拟购票。
- [JMeter 连续抢票与受理等待](../docs/模块文档/票务后端/连续抢票与受理等待.md)：普通入口在突发时为出票保留连接余量。设置 `orders.ordinary-db-reserve: 0` 可关闭；验收同时看 HTTP 返回、最终出票和固定速率的积压。

- 根目录 [票务后端文档](../docs/模块文档/README.md#票务后端)和[票务 MCP 文档](../docs/模块文档/README.md#票务-mcp)：架构、接入、接口和联调验收。高并发演进见[第二卷](../docs/02-高并发购票系统复盘/README.md)。
- `sql/`：数据库初始化与迁移。
- `http/`：IntelliJ IDEA HTTP Client 验证请求。
- `load-tests/`：压测工具与可靠性验证配置，见 [执行说明](load-tests/README.md)；历史批次和报告见 [结果目录](load-tests/results/README.md)。

IntelliJ IDEA 的 Maven 工程入口为本目录的 `pom.xml`。代码生成器从 `backend/` 运行，前端输出路径指向相邻的 `../frontend/`。

## 关键业务链路

普通受理和先入队再受理共用后续占座、出票与恢复逻辑。Business 持久化预留和出票待办，Member 在自己的事务中写票和回执。步骤、状态和失败条件统一见[票务技术详解](../docs/模块文档/票务后端/xin12306-项目技术详解.md)和[两条购票路径](../docs/02-高并发购票系统复盘/04-两条购票路径.md)。

## HTTP 验证

中转查询的接口、增量迁移、模拟数据和验证步骤见 [CSA 中转查询](../docs/模块文档/票务后端/CSA中转查询.md)。

[网关示例](http/local-smoke.http)与[会员示例](http/member-test.http)共用网关模板 8008；按本机配置调整文件顶部 `@gateway`。先登录，再在本机 HTTP Client 私有环境设置 `token`。排位查询用本人模拟订单的 `confirmOrderId`，中转查询的 `travelDate` 为窗口内首程实际乘车日（`yyyy-MM-dd`）。会员 `/test/hello` 同样要登录，不能以匿名 401 判定进程未启动。
