# 压测与可靠性验证

本目录随 Java 工程一起维护，脚本通过自身位置定位 `backend/`。

```text
load-tests/
|-- *.py / *.java           压测、故障注入、审计与诊断工具
|-- concurrent-orders.jmx   共用 JMeter 计划模板
|-- *.sh / *.yml / *.conf   隔离服务启动脚本与配置
`-- results/               每次运行的结果、历史报告与原始证据
```

历史结果从 [results/README.md](results/README.md) 查阅。后续可靠性、全链路、故障和网络对照测试也会自动在 `results/` 下创建独立批次，已有批次不会被覆盖。

本机和 Docker 压测共用 `JMETER_HOME` 指向的 JMeter 安装目录。默认路径是与仓库同级的 `apache-jmeter-5.6.3/`。

| 要验证的问题 | 脚本与结果 | 通过标准 |
|---|---|---|
| 买票最终成功了吗 | [isolated-jmeter.py](isolated-jmeter.py) · [购票样本](results/jmeter-gateway-20261230.md) | 分开统计提交、回执和确认出票，失败请求单列，逐笔对账 |
| 普通入口的限流会不会拖慢受理 | 同一脚本配 `--ordinary-rates`、`--db-reserve` · [对照](results/jmeter-ordinary-20261230.md) | 同时比较 HTTP 与出票 P95、等速到达时的积压 |
| 列表和销售图有没有更快 | [isolated-display.py](isolated-display.py) · [读取样本](results/jmeter-display-20261230.md) | 每轮数量、HTTP 和完整响应相同，再看读吞吐；不产生订单 |

## 隔离网关并发读取

在 `backend/` 打包后运行 `../.venv/bin/python load-tests/isolated-display.py`。与下方购票实验使用相同的本机依赖和独立临时栈。20 个线程交替读取销售图和座位列表，每次核对状态和完整响应。凭据仅供本轮临时使用，保留的计划、JTL、日志和 `audit.json` 在 `results/isolated-display-*/`。可用 `--jar-dir` 指向同名的四个独立服务包。见[实验说明及数据](../../docs/模块文档/票务后端/列表映射与座位销售图复测.md)。

## 一次性隔离网关

在 `backend/` 打包后运行。需要项目虚拟环境、本机 JMeter、Docker 和[隔离脚本](../scripts/isolated_ticketing_smoke.py)指定的三个本地镜像。这条路径会新建临时 MySQL、Redis 和 RocketMQ，自行生成凭据，退出时回收，不使用下文固定压测库的账号或端口。

```sh
sh mvnw -o clean package
../.venv/bin/python load-tests/isolated-jmeter.py --burst 20 100 --rates 50 100 200 --seconds 10
```

普通入口按线程数同步起跑；先入队入口按每秒请求数连续升压。每条输入仅发一次。对账依据为 JTL 业务响应与最终出票，HTTP 202 只表示已入队。每轮保存到独立 `results/isolated-jmeter-*/`，包括计划、JTL、日志及 `audit.json`。登录 CSV 只供本轮临时使用。详细口径见 [JMeter 网关并发验收](../../docs/模块文档/票务后端/JMeter网关并发验收.md)。

使用 `--runner linux` 时，从本机已有的 `neo4j:5.26.0` 镜像启动 JMeter 进程，挂载相同 JMeter 安装目录，走 Docker Desktop 的 `host.docker.internal` 访问临时网关。服务仍在宿主机上；这和下方全 Linux 测试网络的结果不可直接比较。

连续抢票用 `--rounds 16` 复用同一组线程，每轮重新集合、换用新乘客和验证码。仅测同步入口时在命令末尾写 `--rates` 而不跟数值。用 `--ordinary-rates` 把后续持续发压也切到普通入口。`--db-reserve 0` 只在本次隔离环境中关闭普通受理的连接余量。见[同包开关对照](../../docs/模块文档/票务后端/连续抢票与受理等待.md)。

用 `--seat-coalesce-ms 0` 和 `--seat-coalesce-ms 16` 在保持受理余量不变的情况下对比占座读取间隔。仅覆盖当前临时 Business 进程，完整命令和对账见[短批复测](../../docs/模块文档/票务后端/占座短批与连接等待.md)。

## 固定测试栈

启动服务和执行固定栈下单压测前，请在对应终端导出 `MYSQL_PWD` 和 `REDIS_PASSWORD`，分别填写测试 MySQL 的 root 密码和 Redis 密码。启动脚本会为 Member 和 Business 生成本次运行共用的 JWT 签名密钥，也可通过 `JWT_SECRET` 指定。

从仓库根目录查看执行参数：

```bash
python3 backend/load-tests/run-reliability.py --help
python3 backend/load-tests/strict-concurrency.py --help
python3 backend/load-tests/fault-scenarios.py --help
```

启动脚本可从任意工作目录调用，例如 `sh backend/load-tests/start-linux-services.sh`。Compose 的 JAR 挂载仍指向相邻的 `member/target/` 和 `business/target/`。

审计工具的目录参数可以使用完整路径或批次名。以下仅查看参数；实际审计需要对应测试数据库和构建：

```bash
python3 backend/load-tests/audit-strict-results.py --help
python3 backend/load-tests/audit-final-results.py --help
python3 backend/load-tests/issuance-profile.py --help
```

从仓库根目录执行目录管理的离线测试：

```bash
python3 -m unittest discover -s backend/load-tests -p 'test_*.py'
```

复现测试前阅读 [验收矩阵](results/acceptance-matrix-2026-12-02.md)、[已知问题](results/known-issues-2026-12-01.md) 和 [技术来源](reliability-sources-2026-12-02.md)。历史日志和 JSON 清单保留实际执行时的原始路径；审计工具会按批次名定位当前 `results/` 中的对应目录。
