# 管理端 admin

在 `frontend/` 执行一次 `npm ci` 安装共享依赖。在仓库根目录按[配置说明](../../config/README.md)生成开发代理投影，再进入 `frontend/admin/` 启动：

```sh
npm run admin-dev
```

单独验证时在本目录运行：

```sh
node --test tests/*.test.js tests/*.test.cjs
npm run build-admin-prod
```

## 修改管理页面

1. 先在 [views/main](src/views/main/) 找到页面的字段、筛选项和特殊动作。基础数据和每日数据共有 11 页使用[列表组件](src/views/main/records/RecordList.vue)及[请求逻辑](src/views/main/records/useRecords.js)。同参数的在途读取合并；条件改变会取消旧读，写成功强制刷新，写结果不明时先核对。
2. 经停站、车厢和座位的共用规则在 [records](src/views/main/records/)。保留基础与每日页面的日期、可编辑性及站序差异，细节见[页面对照](../../docs/模块文档/票务后端/管理页面精简与复测.md)。
3. [任务页](src/views/main/batch/job.vue)独立调用 Batch。空表和 503 的排法见[任务故障记录](../../docs/模块文档/票务后端/任务管理故障修复.md)。[知识库页面](src/views/main/knowledge.vue)的来源同步需维护者权限，触发任务后检查发布版本和解析警告，见[周期刷新](../../docs/模块文档/知识库/知识库周期刷新.md)。

新增控件时核对[管理端入口](src/main.js)和[共享注册清单](../rail-controls.js)。新增路由专用的表格、日期控件时一并引入样式。
