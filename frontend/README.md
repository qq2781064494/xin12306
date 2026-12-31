# 前端

两套应用现在共用本目录的 `package.json`、`package-lock.json` 和 `node_modules`；在 `frontend/` 运行 `npm ci`。公共库版本已按原两份锁文件合并，应用仅保留自己的专用依赖。Vue CLI 插件通过 `vuePlugins.resolveFrom` 从 workspace 根加载。

接口地址从 Nacos 投影到开发代理和网关公开配置，前端不再读取 `VUE_APP_SERVER`。从仓库根目录执行 `.venv/bin/python tools/devctl start --services frontend`；首次先执行 `tools/devctl config`。启动前核对统一配置，见 [config/README.md](../config/README.md)。

| 应用 | 目录 | 开发命令 | 地址 |
| --- | --- | --- | --- |
| 管理端 | `admin/` | `npm run admin-dev` | `http://localhost:9001` |
| 用户端 | `web/` | `npm run web-dev` | `http://localhost:9000` |

安装完成后分别进入应用目录执行表中命令。查看[管理端页面和回归](admin/README.md)或[用户端查票、购票和同行](web/README.md)。开发代理端口以 `config/local/public.json` 投影为准。

共享浏览器工具由两端入口先于 Vuex 导入。登录页、会员布局和表格等路由分别引入对应组件样式。见[首屏分包与浏览器复测](../docs/模块文档/票务后端/前端首屏分包与浏览器复测.md)。

[销售图复测](../docs/模块文档/票务后端/列表映射与座位销售图复测.md#用户端销售图)覆盖跨日车次始发日、区间位图和车厢分组，浏览器回归在 `web/tests/benchmark-ticket.cjs`。

生产构建分别运行 `npm run build-admin-prod` 和 `npm run build-web-prod`。两端使用同一锁文件和运行配置投影，分别生成构建产物。票务后端启动方式见 [后端说明](../backend/README.md)。

网关端口从开发配置投影读取。任务管理还需要已启动的 Batch 服务与 MySQL、Nacos；404、503、超时和断网会显示错误并结束加载。

两端共享[车站和车次选择器](rail-select.vue)，合并同一接口的在途请求。用户端查票页的中转、单程标签共用一份车站目录，离开页面后释放；管理端车次继续使用会话缓存。新增模板图标时在相应应用的 `src/icons.js` 显式导出；新组件组在[双端入口](start-app.js)或应用的 `src/main.js` 中注册。构建缓存按应用和环境隔离。

在 `frontend/web/` 运行 `node --test tests/*.js tests/*.mjs` 验证请求竞态、余票、跨日和同行计划。可选的[浏览器查票基准](../docs/模块文档/票务后端/浏览器查票与选站复测.md)使用本地生产包和模拟接口。双端构建结果见[性能验收](../docs/模块文档/配置与记忆/全项目性能与精简验收.md)。

任务页请求状态回归：在 `frontend/admin/` 执行 `node --test tests/batch-job.test.cjs`。测试使用模拟接口，不操作真实定时任务。
