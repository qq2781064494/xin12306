# Java 票务工程

当前配置和启动已统一到 [Nacos 配置入口](../config/README.md) 与 [Java 接入说明](../docs/模块文档/配置与记忆/Nacos配置接入.md)。`.env.local` 仅保留为本机一次迁移备份；旧的逐终端导出和随机密钥启动方式不再生效。使用根目录 `.venv/bin/python tools/devctl start --services ticketing` 启动，数据库初始化仍需单独执行。

基于 Spring Boot 3、Spring Cloud Alibaba 和 MyBatis 的 Java 多模块工程。本文命令均以 `backend/` 为工作目录；从仓库根目录先执行 `cd backend`。

当前项目使用 `com.wei.xin12306` 包名。[本地参考项目](../references/README.md) 使用 `com.jiawa.train` 包名，仅用于对照。两套 Vue 前端位于 [frontend/](../frontend/README.md)，知识库、Memo 和同行 Agent 位于 [ai/](../ai/README.md)。

独立 Agent 票务入口位于 `ticketing-mcp/`，19 个工具根据开关和委托范围按需开放，默认不开新购写入。见 [MCP 接入与测试](../docs/模块文档/票务MCP/12306票务MCP接入与测试.md)、[订单与挑战](../docs/模块文档/票务MCP/同行购票意图与原单核验.md) 和 [隔离联调](../docs/模块文档/票务MCP/同行票务隔离联调与验收.md)。

## 本地依赖

以下服务使用本机已有实例，不需要再次安装或创建项目专用 Docker 网络：

| 服务 | 地址/账号 |
| --- | --- |
| MySQL 5.7 | `localhost:3306`，root 密码从 `MYSQL_PWD` 读取 |
| Redis | `localhost:6379/6`，密码从 `REDIS_PASSWORD` 读取 |
| Nacos | `http://127.0.0.1:8848/nacos` |
| RocketMQ NameServer | `127.0.0.1:9876` |
| RocketMQ Broker | `127.0.0.1:10911` |

在 `backend/.env.local` 中保存本机环境变量。Git 已忽略该文件。首次配置时填写 MySQL 和 Redis 密码，用 `openssl rand -hex 32` 分别生成两个独立密钥。

```sh
export MYSQL_PWD='本机 MySQL 密码'
export REDIS_PASSWORD='本机 Redis 密码'
export JWT_SECRET='会员服务、业务服务与网关共用的签名密钥'
export INTERNAL_SERVICE_KEY='会员服务与业务服务共用的内部调用密钥'
```

每个用于启动后端或运行脚本的终端都在 `backend/` 下执行 `. ./.env.local`。IDEA 启动时在运行配置中设置相同的环境变量。使用 `scripts/railway_local.py` 整体启动时，脚本会为缺省的两个密钥分别生成本次运行的随机值。

## 初始化数据库

先创建三个数据库，再按顺序导入对应脚本。脚本包含 Quartz 表、订单表、车次基础数据表和每日车次表。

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

如果已有会员数据，不要直接导入会删除表的完整脚本；应只执行 `sql/member.sql` 中新增表的建表语句，避免覆盖现有数据。

首次验收可以导入独立的演示车次数据，然后调用后台接口生成每日车次、车厢、座位、余票和秒杀令牌：

```bash
mysql -uroot train12306_business < sql/demo-data.sql
curl 'http://localhost:8000/business/admin/train/gen-seat/G1001'
curl 'http://localhost:8000/business/admin/daily-train/gen-daily/2026-11-08'
```

## 固定真实运行图

已提供3,423条真实车站和500趟真实车次的完整时刻样本，其中16趟跨夜。
按固定模板每天重复生成，车厢、库存和票价由项目模拟。
迁移、导入、启动和跨天日期约定见 [固定运行图接入说明](../docs/模块文档/票务后端/固定运行图接入说明.md)。

已有本机数据库先执行增量迁移与导入，不要重新运行完整建表脚本：

```bash
python3 scripts/railway_setup.py
python3 scripts/railway_data.py import
```

Business启动和每日00:10会补齐15天乘车窗口，包含跨夜所需的更早始发实例。
已有每日实例直接保留，重复生成不会清空已售库存。
管理端“业务管理 → 每日车次”展示日批进度、执行记录和下次执行时间，并提供“立即补跑”。
以后在基础数据中录入车次和经停时刻即可参加日批，未配置编组时自动建立模拟车厢。

## 编译与启动

```bash
sh mvnw -DskipTests clean package
```

按以下顺序分别启动四个服务：

```bash
sh mvnw -pl member spring-boot:run
sh mvnw -pl business spring-boot:run
sh mvnw -pl batch spring-boot:run
sh mvnw -pl gateway spring-boot:run
```

服务端口如下：

- Gateway：`8008`（实际值由 Nacos 决定）
- Member：`8001/member`
- Business：`8002/business`
- Batch：`8003/batch`

启动后，四个服务应在 Nacos 注册为 `gateway`、`member`、`business`、`batch`，并显示健康实例。

## 前端

```bash
cd ../frontend/admin && npm ci && npm run build-admin-prod
cd ../web && npm ci && npm run build-web-prod
```

管理端开发模式执行 `npm run admin-dev`，用户端执行 `npm run web-dev`。生产环境接口地址已配置为 `http://localhost:8000`。

管理端开发配置默认指向本机启动脚本使用的 `8008`。若按上述逐服务命令启动 Gateway 并保留默认 `8000`，启动管理端时用 `VUE_APP_SERVER=http://localhost:8000 npm run admin-dev` 覆盖。任务页 404、无限加载及 Batch 漏启动的修复与验证见[任务管理故障记录](../docs/模块文档/票务后端/任务管理故障修复.md)。

## 配套目录

- 根目录 [票务后端文档](../docs/模块文档/README.md#票务后端)和[票务 MCP 文档](../docs/模块文档/README.md#票务-mcp)：架构、接入、接口和联调验收。高并发演进见[第二卷](../docs/02-高并发购票系统复盘/README.md)。
- `sql/`：数据库初始化与迁移。
- `http/`：IntelliJ IDEA HTTP Client 验证请求。
- `load-tests/`：压测工具与可靠性验证配置，见 [执行说明](load-tests/README.md)；历史批次和报告见 [结果目录](load-tests/results/README.md)。

IntelliJ IDEA 的 Maven 工程入口为本目录的 `pom.xml`。代码生成器从 `backend/` 运行，前端输出路径指向相邻的 `../frontend/`。

## 关键业务链路

1. 用户通过 Gateway 注册、发送验证码并登录，Gateway 使用 JWT 白名单和认证过滤器。
2. Business 创建确认订单后发送 `CONFIRM_ORDER` RocketMQ 消息。
3. RocketMQ 消费者按日期和车次抢 Redis 锁，批量处理初始订单。
4. 出票时校验余票、座位区间和选座偏移；座位、区间余票、会员车票和订单状态在本地事务中提交。
5. 失败订单进入失败或无票状态，不会永久停留在处理中。

## HTTP 验证

中转查询的接口、增量迁移、模拟数据和验证步骤见 [CSA 中转查询](../docs/模块文档/票务后端/CSA中转查询.md)。

关键接口样例位于 [http/local-smoke.http](http/local-smoke.http)。可以使用 IntelliJ IDEA HTTP Client 执行；先登录获取 token，再替换文件中的变量。
