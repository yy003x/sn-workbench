---
design_id: workbench-information-architecture-design
design_type: information-architecture
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---

# Workbench 信息架构

| 路径 | 当前语义 | 生命周期 |
|---|---|---|
| `.bin/` | 外部可直接执行的仓库命令面 | Git 事实源 |
| `apps/` | app 壳、机器数据、入口、文档和测试 | Git 事实源 |
| `wb/` | Workbench Python 实现 | Git 事实源 |
| `ui/` | Web 工作台实现、UI 文档与测试 | Git 事实源 |
| `scripts/` | 项目内部入口与维护脚本 | Git 事实源 |
| `configs/` | 人维护的共享、项目和本机覆盖配置 | shared/project 跟踪；`configs/local/` ignored |
| `skills/` | skill 源资产 | Git 事实源 |
| `rules/` | 当前强规则 | Git 事实源 |
| `memory/`、`<project>/memory/` | 当前有效长期上下文 | Git 事实源 |
| `documents/designs/contracts/` | 当前已生效设计契约 | Git 事实源 |
| `documents/designs/pending/` | 尚未完成实施的当前设计 | 完成后收敛或删除 |
| `documents/research/` | 跨项目且仍有效的研究证据 | Git 事实源 |
| `documents/learning/` | 当前待处理学习候选与仍有效参考 | 候选终结后删除 |
| `documents/insights/` | 当前有效洞察 | 失效后删除 |
| `<project>/documents/` | 当前项目指南及项目专属设计、研究、洞察 | Git 事实源；分类按需创建 |
| `<project>/knowledge/` | 项目知识事实与派生索引 | 对应 manager 管理 |
| `<project>/outputs/` | 当前用户交付物与外部源数据包 | 由 producer 管理 |
| `outputs/` | 无法归属单个项目的交付物 | 由 producer 管理 |
| `runs/` | 活动运行态 | 终态后清理 |
| `.cache/` | 可重建的本机共享缓存 | Git ignored |
| `archives/` | `wb-lifecycle` 归档根 | Git ignored |
| `history/tasks/` | `wb-finalize` 脱敏 TaskRecord 语义快照 | Git 跟踪，随仓库同步 |
| `runs/global/wb-finalize/state/` | `wb-finalize` 本机并发锁 | Git ignored；pending 直接从 TaskRecord 派生 |
| `~/.sn/sessions/`、`~/.sn/state/runtime.db`、`~/.sn/tmp/` | 外部 `sn-cli` 管理的 Session facts、Run 权威状态和临时运行数据 | 按 Runtime retention 管理 |

`history/` 只保存任务级语义，不复制 Agent 会话、Provider transcript 或 Runtime result；UI/BFF 经 `sn-cli` 查询 `~/.sn`。
