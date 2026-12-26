# 共享中间件

整个项目复用一套实例；应用不得在各自目录创建 Redis、MySQL、Nacos 或消息队列副本。`compose.yaml` 是新机器的唯一创建入口，已有机器通过 `tools/middlewarectl` 检查、启动已有容器，不对已有容器执行 `compose up`、删除或重建。

| 类型 | 现有容器 | 使用范围 |
| --- | --- | --- |
| MySQL | `mysql` | member、business、batch、memo 分数据库 |
| Redis | `redis` | 票务逻辑库 6；memo 逻辑库 8；独立测试用 15；禁止 FLUSHALL |
| Nacos | `nacos` | 所有服务；环境使用 namespace，服务使用 Group/只读账号 |
| RocketMQ | `rmqnamesrv`、`xin12306-railway-broker` | 共用一套 NameServer/Broker，业务使用 topic/group 区分 |
| Milvus | `milvus-standalone` | memo；collection、用户过滤和配置独立 |
| Milvus 的存储依赖 | `milvus-etcd`、`milvus-minio` | 各一份，为同一 Milvus 提供元数据和对象存储 |
| Neo4j | `memo-neo4j` | memo 可选图投影；关闭时不启动 |

中间件地址只在 Nacos `SHARED/infrastructure.yaml` 中维护。逻辑数据库、集合、队列和账号由各模块声明；共享实例不等于共享数据权限。修改实例地址前必须迁移数据，不能仅改配置让应用连到空库。

当前旧 Nacos 没有挂载持久卷，本次在同一容器中启用鉴权，原文件与停止状态的数据备份存于被 Git 忽略的 `config/local/`、`runtime/nacos-before-auth/`。删除该容器仍会丢失其工作层；未来切换持久卷前先导出/备份并验收恢复，不能把它当无数据容器重建。

新机器使用 `compose.yaml` 前准备独立基础设施引导凭据，保存在被忽略的 `.env.infrastructure.local`。Nacos 启动认证的 token secret、server identity 和 MySQL/Redis 密码属于基础设施引导项，不能从尚未启动的 Nacos 自己获取。应用不需要拿到这些服务器引导密钥。
