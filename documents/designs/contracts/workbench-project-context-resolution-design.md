---
design_id: workbench-project-context-resolution-design
design_type: contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-07-27
---

# Workbench Project Context Resolution 契约

## 解析优先级

```text
显式 --project
  > cwd / input path
  > producer / process context
  > process env 的 WB_PROJECT（manager default_project_id 经 set_active_project 写入此层，source 标 manager.default_project_id）
  > 根 .env 的 WB_PROJECT
```

- 写命令无法解析 project id 时失败。
- 列入 `configs/skills.yaml` 的 skill 以 `projects` 为适用项目边界，不能被解析结果绕过；未列入的 skill 不受该目录契约约束。
- `--project all` 仅用于明确支持的只读聚合命令。
- `WB_PROJECT` 是单进程上下文；scheduler 生效的 project 集合使用 process env / 根 `.env` 的 `WB_SCHEDULE_SCOPE`，多个 project id 使用英文逗号分隔。
- status、doctor 和结构化日志输出解析后的 `project_id` 与 `source`。

## API/UI

API 与 UI 显式携带 project id，不通过 `chdir` 切换进程上下文。Project 信息暴露当前项目根、documents、outputs 与 knowledge；chat session 与 runtime run 属于活动运行态，不是项目数据 bucket。

## Global owner

Repo-scope owner 不因 `--project` 改变写入根。Agent Runtime 数据由 `sn-cli` 写入 `~/.sn/`，Session 可携带 project metadata 但不写入 Workbench project bucket；`wb-learning` 写根级 `documents/learning/` 和 `documents/insights/`。

Hybrid-scope owner 可同时声明 repo 与 project target：`wb-design`、`wb-research` 只有在显式选择 project 时才解析 `<project>/documents/...`，但活动写入事务仍使用 `runs/global/<skill>/`。
