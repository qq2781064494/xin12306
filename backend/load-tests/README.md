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

启动服务和执行下单压测前，请在对应终端导出 `MYSQL_PWD` 和 `REDIS_PASSWORD`，分别填写测试 MySQL 的 root 密码和 Redis 密码。启动脚本会为 Member 和 Business 生成本次运行共用的 JWT 签名密钥，也可通过 `JWT_SECRET` 指定。

本机和 Docker 压测共用 `JMETER_HOME` 指向的 JMeter 安装目录。默认路径是与仓库同级的 `apache-jmeter-5.6.3/`。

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
