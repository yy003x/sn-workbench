# Workbench API

Python 实现位于本目录 `apps/api/`。现有服务管理入口是 `.bin/agent_python api`，ASGI 为 `apps.api.main:app`。
专家工作台由本应用持有 Workspace 登记、对话、任务执行和恢复状态。连接方式、历史导入要求和命令示例见[专家接入说明](docs/expert-workbench.md)。
当前 Runtime v9 身份、分页、SSE、错误及安全边界见 [集成说明](docs/runtime-integration.md)。
离线生成 OpenAPI：`.bin/agent_python api-openapi`；此命令不启动 API 或 Runtime。

- `app.json`：API app 元数据和 entrypoint。
- `conf/`：API 专属非敏感配置说明；当前运行偏好写入 `runs/global/api/state/current/config.json`。
- `docs/`：API 长期说明。
- `tests/`：API 层测试。

隔离真实 Runtime／浏览器夹具：先 `.bin/agent_python web build`，再以显式测试用 `SN_CLI_BIN` 运行
`.bin/agent_python api-fixture --serve`。此入口仅创建临时数据；TLS 限制和完整验收命令见集成说明。
