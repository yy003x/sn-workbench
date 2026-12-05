---
design_id: ai-workbench-architecture
design_type: architecture
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-04
---


# ai-workbench 架构

## 定位

`ai-workbench` 是个人 AI 工作台和 Agent 控制面。它管理 project scope、业务 task、context、skills、knowledge、Lark、schedule、API 与 UI；通用 Agent Runtime 统一委托外部 Go `sn-cli`。

## 目标分层

```text
User / UI / API
    ↓
Workbench Task / Session View
    ↓
Workspace + Context + Memory
    ↓
wb/task/sn_cli.py
    ↓
sn-cli Runtime / Provider
    ↓
Artifacts
```

## 模块职责

| 模块 | 职责 | 当前 owner |
| --- | --- | --- |
| `workspace` | Project scope、owner、路径与活动运行目录治理 | `apps/workspace`, `wb/workspace` |
| `task` | 业务任务、workflow 状态、调度执行和 Runtime BFF | `wb/task` |
| `context` | 为任务构造本地上下文、项目摘要、记忆注入 | `wb/agent`, `rules/`, `memory/` |
| `task_record` | 收尾任务语义、skill why/what/how、结果与用户反馈 | `wb/agent/finalize.py`, `history/` |
| `router` | 按确定性优先级和语义上下文选择唯一业务 owner | `rules/routing-policy.md`、`public/wb-chat/`、`apps/agent/skill_router.py`、`apps/agent/chat_router.py` |
| `runtime` | profile execution、Run、Session、Agent loop、context manifest 与状态控制 | 外部 Go `sn-cli`、`~/.sn/` |
| `providers` | Codex、Claude、OpenAI-compatible、Anthropic-compatible、tmux | 外部 Go `sn-cli`、`~/.sn/configs/` |
| `artifacts` | Workbench 业务报告与发布包；Runtime result 只经 `run result` 查询 | `outputs/`、`runs/`；外部 Go `sn-cli` |
| `memory` | Workbench 长期事实、TaskRecord 与稳定偏好 | `memory/`、`history/`、`wb/agent` |
| `schedule` | 定时触发 task，管理 launchd 和周期性工作流入口 | `apps/schedule`, `wb/schedule` |
| `ui` | Web 工作台、任务输入、日志和产物查看 | `ui` |
| `api` | FastAPI 服务接口，暴露工作台能力 | `apps/api`, `wb/api` |

## 代码布局方向

项目根目录就是 ai-workbench 根目录；Python app 壳统一收敛到 `apps/`，实现统一收敛到 `wb/`：

```text
apps/
memory/
ui/
wb/
```

`apps/<id>/` 承接 app 壳、机器数据 `conf/`、文档、测试和入口；task 与 workflow 实现统一放入 `wb/task/`。`wb/` 下只保留 `wb/<owner>/` 一层 Python package，owner 内使用直接模块文件承载实现。通用 Runtime 不在 Workbench 内保留 Python 副本。完整根目录与 owner 列表以 `apps/workspace/conf/workspace.yaml#layout` 为权威。

## 边界原则

- `sn-cli` 是 Provider、execution、run、session、history、context manifest 和 runtime memory 的唯一 owner。
- Workbench 当前只接受 `sn-cli contract_version=3`；启动时按
  `exec|req|profile|session|run|tmux|server` namespace 探测当前二进制能力，
  health/config 接口暴露可用操作与诊断信息。
- `schedule` 只负责时间触发和 job 注册，执行必须经 `wb.task.service`。
- `task` 承接 Workbench 业务 task/workflow，并通过 `wb/task/sn_cli.py` 调用 `sn-cli`；不复制 Provider 执行器或会话存储。
- `providers` 只负责工具接入，不判断用户意图。
- `context` 只负责准备输入事实，不调用 provider。
- `router` 决定业务 owner 与 interaction mode；目标 skill 持有 Model Stage 业务契约。采用
  `wb-subagent` 的 Codex/Claude Stage 用闭合 request 和 manager-resolved fresh native subagent
  执行，不允许 inline；其它交互式 Stage 保留其 host-task contract。headless 才按登记选择
  `sn_cli/profile`，Session/Run 则保持 owner-managed `sn_cli/session`。
- Session 规范化消息写 `~/.sn/sessions/`；Run 权威状态写
  `~/.sn/state/runtime.db`，Session 通过 `run_id` 关联结果，不复制大对象。
- 有会话意图的执行按 Profile 类型使用 `session exec|req <profile-id>`；
  后台 durable queued 调用加 `--queue`，状态、结果、取消和恢复统一
  使用 `run get|result|cancel|reconcile`。
- UI/BFF 只调用当前公开的 `sn-cli exec|req|profile|session|run|tmux|server`，不直接读写
  `~/.sn`；旧 `history|task|command|daemon` namespace 不再作为兼容入口。
- 仓库根 `history/` 是命名独立的 Workbench TaskRecord 存储，不等于 `sn-cli history`；它不读取 `~/.sn`，只由 `wb-finalize` 写入脱敏任务语义。
- Workbench memory 提供项目事实；Runtime memory 的 candidate 与 durable 晋升由 `sn-cli` 契约管理，二者不互相冒充 owner。
- `api` 和 `ui` 是入口层，不承载核心业务规则。

依赖方向固定为 `wb/schedule -> wb/task -> sn-cli`，禁止 `wb/task` 反向读取 scheduler 配置，也禁止 API/UI 绕过 BFF 拼 Provider 命令或 `~/.sn` 路径。

## 当前优先路径

Workbench 当前只保留薄 `SnCLIClient`、API view model、业务编排和 TaskRecord manager。新增 Provider、profile、会话、执行、Skill/Tool context manifest 或 Runtime memory 能力必须落到 Go Runtime；任务收尾语义和用户满意度则由 Workbench 自己记录，二者没有存储依赖。
