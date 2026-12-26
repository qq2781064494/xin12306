# 前端

两套应用现在共用本目录的 `package.json`、`package-lock.json` 和 `node_modules`；在 `frontend/` 运行 `npm ci`。公共库版本已按原两份锁文件合并，应用仅保留自己的专用依赖。Vue CLI 插件通过 `vuePlugins.resolveFrom` 从 workspace 根加载。

接口地址从 Nacos 投影到开发代理和网关公开配置，前端不再读取 `VUE_APP_SERVER`。从仓库根目录执行 `.venv/bin/python tools/devctl start --services frontend`；首次先执行 `tools/devctl config`。下文原有独立安装/环境变量方式已退役，统一入口见 [config/README.md](../config/README.md)。

| 应用 | 目录 | 开发命令 | 地址 |
| --- | --- | --- | --- |
| 管理端 | `admin/` | `npm run admin-dev` | `http://localhost:9001` |
| 用户端 | `web/` | `npm run web-dev` | `http://localhost:9000` |

从仓库根目录进入对应应用：

```bash
cd frontend/admin
npm ci
npm run admin-dev
```

```bash
cd frontend/web
npm ci
npm run web-dev
```

生产构建分别运行 `npm run build-admin-prod` 和 `npm run build-web-prod`。每个应用的依赖、环境配置和构建产物独立维护。票务后端启动方式见 [后端说明](../backend/README.md)。

管理端开发配置默认连接 `http://localhost:8008`，对应本机票务启动脚本的网关。如果手动启动的网关使用其他端口，可在启动时通过 `VUE_APP_SERVER` 覆盖，例如 `VUE_APP_SERVER=http://localhost:8000 npm run admin-dev`。任务管理还需要已启动的 Batch 服务与 MySQL、Nacos；404、503、超时和断网会显示错误并结束加载。

任务页请求状态回归：在 `frontend/admin/` 执行 `node --test tests/batch-job.test.cjs`。测试使用模拟接口，不操作真实定时任务。
