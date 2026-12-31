# 用户端 web

在 `frontend/` 运行一次 `npm ci` 安装两端共享依赖。开发前在仓库根目录按[配置说明](../../config/README.md)准备 `config/local/public.json`，再进入 `frontend/web/`。启动时从网关取 `/app-config.json`，不要在浏览器配置里放 Nacos 凭据。

```sh
npm run web-dev
```

单独验证时，仍在本目录执行：

```sh
node --test tests/*.js tests/*.mjs
npm run build-web-prod
```

## 从页面追到请求

- [入口](src/main.js)在 Vuex 之前引入[会话工具](../browser-tools.js)。[会员布局](src/views/main.vue)加载业务控件；表格和日期选择器跟随页面。[分包与资源路径](../../docs/模块文档/票务后端/前端首屏分包与浏览器复测.md)。
- [查票页](src/views/main/ticket.vue)以实际乘车日查票。选中记录的始发日用于[销售图](src/views/main/seat.vue)和预订。跨午夜时两者可能不同。单程和中转共用[选站目录](../rail-select.vue)，不会因此共用余票结果。
- [订单页](src/views/main/order.vue)在拿到请求号或订单号后立即查询。排队请求受理后才切换到订单号；取消不确定时复查原单。参见[等待及异常处理](../../docs/模块文档/票务后端/购票等待性能复测.md)和[状态回归](tests/order-wait.test.js)。
- [同行刷新](src/views/main/useTrips.js)区分用户操作后的追踪和空闲刷新。按[回放步骤](../../docs/模块文档/同行Agent/同行页面刷新复测.md)核对事件游标及跨会话隔离。

浏览器复测须先构建，再按[前端运行说明](../README.md)指定浏览器和生产包。前端回放的固定接口耗时与[JMeter 经网关压测](../../docs/模块文档/票务后端/JMeter网关并发验收.md)分别统计。
