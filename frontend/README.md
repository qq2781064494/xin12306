# 前端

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
