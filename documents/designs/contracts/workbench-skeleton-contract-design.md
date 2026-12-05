---
design_id: workbench-skeleton-contract-design
design_type: skeleton-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-15
---

# Workbench 骨架契约

## 代码与入口

- `apps/<id>/` 是唯一 Workbench Python 实现落位：runtime、CLI、契约测试与固定机器数据（`conf/`）都在 app 内；跨项目平台底座是 `apps/workspace/` 顶层模块（`PLATFORM_BASE` 清单制），根级 validator/smoke 治理面在 `apps/workspace/cli/`。
- `.bin/` 是外部日常命令面；`scripts/` 是内部入口和维护脚本。
- `skills/` 是 skill 源资产；`skills/index.json` 由 `apps.agent.skill_index` 生成；平台 `wb-*` 与项目 skill 的分层和划分见 `workbench-skill-boundary-contract.md`。
- `apps/workspace/conf/workspace.yaml` 定义根目录与 Python package 结构。

## Owner

| Owner | 路径 |
|---|---|
| workspace governance | `apps/workspace/`（顶层底座 + `cli/` 治理面） |
| agent controls / task records | `apps/agent/`、`history/` |
| task / Runtime BFF | `apps/workspace/task/`、`apps/workspace/sn_cli.py` |
| runtime/provider | 外部 Go `sn-cli`、`~/.sn/` |
| task/schedule | `apps/workspace/task/`、`apps/schedule/` |
| knowledge | `apps/knowledge/` |
| content | `apps/content/` |
| Lark | `baigong/apps/lark*/`（baigong 单项目域，`project_code_packages` 登记） |
| API/UI | `apps/api/`、`ui/` |
| Guanlan | `guanlan/apps/stock/`（guanlan 单项目域，`project_code_packages` 登记） |

依赖方向固定为 `apps/schedule -> apps.workspace.task -> sn-cli`。Provider adapter、run/session/history 与 Runtime memory 只在 Go Runtime 实现；API、UI 与 app wrapper 不复制核心规则，也不直接读写 `~/.sn`。`wb-finalize -> history/` 是独立的任务语义记录路径，不依赖该 Runtime 链路。

## 资产

规则、skill、配置、记忆和设计契约只描述当前功能。Workbench 业务活动状态写 `runs/`；脱敏 TaskRecord 写入 Git 跟踪的 `history/tasks/`，pending 直接从 TaskRecord 派生，并发锁写 `runs/global/wb-finalize/state/`；Agent execution、session、history、state 与 memory 写 `~/.sn/`。
