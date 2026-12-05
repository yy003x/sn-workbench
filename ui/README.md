# Workbench Web

所有 Web 页面共用本目录的 TypeScript、Vite 入口和同源 Python API。首页进入对话。主导航提供 `/chat` 对话、`/flows` 流程、`/tasks` 任务和 `/assets` 资产。链接中的 `project` 保留选定项目，`workspace` 指向项目内的执行专家。`/settings` 可打开模型列表与服务控制台。`/sinan` 保留原 Runtime 会话、任务和设置页面。

- `src/entry.ts` 启动 Vue 应用。`src/center-app.vue` 按需加载页面，`src/pages/runtime-page.vue` 在同一应用内装配原 React 工作区。
- components/ 提供共用工作区、任务、消息与资产展示，三项目不复制页面。
- api.ts 负责单次请求与产品错误；types.ts 只引用生成 DTO 和 UI 类型。
- workbenchState.ts 负责轻量 scope、请求版本／中止、游标和 SSE 逻辑。

从仓库根执行：

```bash
.bin/agent_python web gen:api
.bin/agent_python web typecheck
.bin/agent_python web test
.bin/agent_python web build
```

gen:api 从当前 Python 源码离线导出 OpenAPI 到临时目录，再生成 src/api.generated.ts；
不连接 8765、不启动服务、不手写响应 DTO。重复生成应字节一致。

需要浏览器时，使用 [隔离服务与验收说明](../apps/api/docs/runtime-integration.md)。
测试工作区与正式工作区不能混用；未就绪／未知能力禁止提交，断线不代表任务结束，
未知提交只允许刷新查找，不自动重放 POST。结果和取消状态以 Runtime readback 为准。
