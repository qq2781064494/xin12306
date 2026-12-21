# 可靠出票技术依据

实际依赖：Spring Boot 3.0.0 / Spring Framework 6.0、MySQL Connector/J 8.0.22、MySQL 5.7.44、rocketmq-spring 2.2.3、JMeter 5.6.3。2026-12-02 联网查询；后续随实际验证补充。

- RocketMQ 官方消费最佳实践：https://rocketmq.apache.org/docs/bestPractice/01bestpractice/ 。重复消费无法由消息 ID 保证消除，必须使用业务标识去重。本次采用订单 ID + 会员数据库回执唯一主键，在同一事务保存整批车票。
- Spring Framework 6.0 TransactionTemplate API：https://docs.spring.io/spring-framework/docs/6.0.8/javadoc-api/org/springframework/transaction/support/TransactionTemplate.html 。模板管理事务生命周期；本次将订单认领、库存和持久化出票事件包在同一事务，未提交时退出可由数据库回滚。API 为 6.0 系列，仍须由项目实际 6.0.2 运行验证。
- MySQL 5.7 官方手册：https://downloads.mysql.com/docs/refman-5.7-en.pdf ，14.7.2.4：锁定读取的锁在提交或回滚后释放，不能依赖事务外的 FOR UPDATE 提供保护。
- Connector/J 官方字符集说明：https://dev.mysql.com/doc/connector-j/en/connector-j-connp-props-session.html 。8.0.25 及之前默认沿用服务端字符集；显式 characterEncoding 可指定连接编码。此次隔离启动参数遗漏该值，数据库站名原始 UTF-8 正常，但每日写入变成问号并触发唯一键冲突；已加入 UTF-8 参数，等待重试确认。
- JMeter 官方最佳实践：https://jmeter.apache.org/usermanual/best-practices.html 。负载测试使用 CLI；大规模压测应关注发压端资源并考虑分布式发压。当前同机运行，结果只能描述本机测试条件，不据此宣称稳定生产容量。

以上资料支持实现选择，不代替单笔、多乘客、故障注入和逐级并发验收。
