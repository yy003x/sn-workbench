---
design_id: workbench-api-contract-design
design_type: contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-04
---

# Workbench API 契约

FastAPI 只提供入口与数据整形，业务规则归对应 `wb/*` owner。

## 公开稳定接口

| 领域 | Endpoint |
|---|---|
| 健康与状态 | `GET /api/health`、`GET /api/state`、`GET /api/agent` |
| Project | `POST /api/project/switch` |
| Runtime 配置 | `GET/POST /api/config/runtime`、`POST /api/config/runtime/validate` |
| Skill inventory | `GET /api/skills`、`GET /api/workbench/skills` |
| Chat session | `GET/POST /api/chat/sessions`、`POST /api/chat/sessions/delete`、`GET/DELETE /api/chat/sessions/{id}`、`POST /api/chat/sessions/{id}/messages` |
| Session runtime | `POST/GET /api/chat/sessions/{id}/runtime`、`GET .../operator`、`GET .../logs`、`POST .../stop` |
| Runtime run | `GET/POST /api/runtime/runs`、`POST /api/runtime/project-summary`、`GET .../{run_id}`、`GET .../logs`、`POST .../send|stop` |
| Workbench 视图 | `GET /api/workbench/tasks`、`/rules`、`/rules/{name}`、`/knowledge` |
| 文件与产物 | `GET /api/outputs`、`GET /api/files`、`POST /api/files/open` |
| Knowledge | `GET /api/kb/search` |
| Design | `GET /api/design/prototypes/{filename}` |
| Content | `POST /api/content/draft` |
| Content delivery | `GET/POST /api/workflows/content-delivery/runs`、`GET .../{run_id}`、`POST .../continue|cancel` |

## Project 与存储

- Project API 显式传递或返回 `project_id`，不改变服务进程 cwd。
- Chat session 由 `sn-cli` 持久化到 `~/.sn/sessions/`，不进入 Workbench 项目 bucket。
- Runtime Run 权威状态由 `sn-cli` 管理在 `~/.sn/state/runtime.db`；API 不直接访问
  Runtime 文件系统。
- API 通过 `wb/task/sn_cli.py` 调用公开的
  `sn-cli exec|req|profile|session|run|tmux|server` namespace，并按当前二进制做 capability
  probe；BFF 只做 view model 整形、轮询和错误映射。

## Runtime 请求

Workbench API 只接受已登记的 profile 和公开 task/session 参数，不接受任意 binary、argv 或 provider env 直传。Profile choices 与 validate 均来自 `sn-cli`；模型、权限、Provider 参数和敏感环境解析由 Runtime owner 校验，BFF 不复制规则。

领域 workflow 由对应 app/task owner 维护；FastAPI 只暴露创建、查询、继续和取消入口，不把领域状态机升级为通用 Workbench Workflow Runtime。
