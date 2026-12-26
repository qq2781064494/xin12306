# 统一配置入口

Java、知识库、memo 和前端使用相同的 Nacos 约定。地址唯一来源是 `SHARED/infrastructure.yaml`；各应用读取自己组的 runtime/credentials，敏感共享配置单独授权。

## 安装与引导

根目录使用独立 Python 3.11 环境，不继承个人 Conda 包：

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -r config/python.lock -e shared/python-config -e ai/memo
```

前端在 `frontend/` 执行 `npm ci`，使用一个 workspace 和锁文件。Java 依赖由 `backend/pom.xml` 统一管理，四个服务使用 Hikari，MySQL 驱动与生成器插件引用同一版本属性。

首次维护参考 `bootstrap.env.example` 创建被忽略的 `.env.bootstrap.local`。应用优先使用 `config/local/bootstrap-服务名.env` 的只读账号；发布工具使用 `bootstrap-config-admin.env` 的项目发布账号。新机器需要维护者提供对应引导身份，不提交真实文件。

现有 Nacos 已通过 `tools/nacos-auth.py` 备份并启用鉴权。该工具只适用于原来为空、未鉴权的本机实例；正常环境不要重复执行。它不创建另一个 Nacos。

## 一次迁移与发布

```bash
.venv/bin/python tools/configctl migrate
.venv/bin/python tools/configctl validate
.venv/bin/python tools/configctl publish
.venv/bin/python tools/configctl status --service knowledge
```

`migrate` 显式导入旧本机设置，生成 0600 的 `config/local/bundle.json` 和校验快照；正常服务没有旧文件回退。未鉴权的 Nacos 会拒绝发布。发布保留整组回滚副本并有界回读；失败恢复本项目旧配置，成功后仍须重启应用。

日常参数在 Nacos 维护，不要反复 migrate 覆盖维护者的修改；重新整组发布前核对 bundle 与实际配置。真实 bundle 和回滚副本不能提交。

## 启动

```bash
.venv/bin/python tools/middlewarectl status
.venv/bin/python tools/devctl config
.venv/bin/python tools/devctl check --services ticketing,knowledge,memo,frontend
.venv/bin/python tools/devctl start --services ticketing,knowledge,memo,frontend
.venv/bin/python tools/devctl status
.venv/bin/python tools/devctl stop
```

记忆 worker 通过 `--services memo-worker` 单独启动，避免维护时自动补跑历史提取任务。启动器只管理自己记录且命令身份匹配的进程，端口冲突时不终止其他应用。

本机知识库当前端口为 **8013**：8011 被其他桌面应用占用，未结束那个应用。管理端通过网关代理 `/kb-api`，MCP 检查客户端也从 Nacos 读取地址。前端挂载前只读取 `/app-config.json` 的公开字段；代理配置不包含 Nacos 凭据。

## 生效和边界

配置拒绝重复键、循环/缺失引用、错误类型、未知 KB 字段和非法预算。请求读取内存中的不可变快照，多跳检索不逐跳访问 Nacos；Python 首次启动不能暗中读取个人目录或 SDK 磁盘缓存。

**本次交付统一为重启生效，未交付自动热更新或完整跨服务发布事务。** 文档、记忆、分类、授权、Token、任务及发布状态保留在原数据存储。旧 `.env`/JSON 作为本机备份保留；生产入口已切到 Nacos，临时测试可显式注入 fixture。

中间件见 [infra/README.md](../infra/README.md)，过程与验证见 [实施记录](../ai/docs/统一配置重构实施记录.md)。
