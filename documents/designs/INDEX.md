# Design Documents

`documents/designs/` 保留平台级和跨项目的既有 contract 历史证据；单项目既有 contract 位于 `<project>/documents/designs/`。这些文件由 `wb-repo` 只读检查，不恢复旧 workflow，不批改历史 metadata；`wb-design` live manager 已退役。

## 目录

| 路径 | 用途 | 读取语义 |
| --- | --- | --- |
| `contracts/` | 当前有效的架构、API、数据、owner 和运行时契约 | 默认作为当前事实源 |
| `pending/` | 尚未完成实施的已确认设计和阶段计划 | 只在执行对应任务时读取 |

实现完成后，仍有效的约束必须收敛进 `contracts/`；不再有效的设计删除。迁移过程、旧结论、任务记录、归档和重复索引只通过 Git 追溯，不保存在当前工作树。

## 核心契约

| 文档 | 用途 |
| --- | --- |
| [`contracts/workbench-skeleton-contract-design.md`](contracts/workbench-skeleton-contract-design.md) | Workbench 骨架、资产归属、app 壳、`apps/<id>/` 与平台底座、skill 和 rules 落位。 |
| [`contracts/agent-python-unified-entry-and-app-owned-runtimes.md`](contracts/agent-python-unified-entry-and-app-owned-runtimes.md) | 统一执行入口 `.bin/agent_python`、命令注册表、apps 实现落位、project/skill 独立化与退役门禁。 |
| [`contracts/retire-wb-package-into-apps-workspace.md`](contracts/retire-wb-package-into-apps-workspace.md) | `wb/` 顶级包退役：平台底座迁入 `apps/workspace/` 顶层（`PLATFORM_BASE` 清单制）与 `cli/` 治理面，落位登记与门禁同步。 |
| [`contracts/baigong-lark-apps.md`](contracts/baigong-lark-apps.md) | baigong lark 域垂直迁移：单项目域归 `<project>/apps/<domain>`（project-app zone + 反向依赖门禁），命令 id 稳定；Phase B 三包分层（lark_cli/lark_runtime/lark_assistant + 分层门禁）已实施。 |
| [`contracts/workbench-project-data-contract-design.md`](contracts/workbench-project-data-contract-design.md) | 数据分类、目录落盘、owner、producer 和命名。 |
| [`contracts/workbench-skill-boundary-contract.md`](contracts/workbench-skill-boundary-contract.md) | 平台 `wb-*` 与项目 skill 的分层、划分三原则、资产归位与依赖方向不变式。 |
| [`contracts/workbench-project-context-resolution-design.md`](contracts/workbench-project-context-resolution-design.md) | project id 解析、source 可观测和 API/UI project scope。 |
| [`contracts/workbench-skill-role-contract.md`](contracts/workbench-skill-role-contract.md) | `wb-chat`、`wb-repo`、`wb-design`、`wb-work` 与其它 `wb-*` 的角色、路径和 Workflow。 |
| [`contracts/workbench-task-history-contract-design.md`](contracts/workbench-task-history-contract-design.md) | `wb-finalize` TaskRecord、用户反馈闭环、存储与学习消费契约。 |
| [`contracts/workbench-workflow-contract.md`](contracts/workbench-workflow-contract.md) | owner skill 的轻量 Workflow、只读 review 与职责边界。 |
| [`contracts/workbench-model-stage-contract.md`](contracts/workbench-model-stage-contract.md) | Model Stage ID、`skill-execution` 与 sn-cli profile 的配置边界。 |
| [`contracts/wb-design-sn-cli.md`](contracts/wb-design-sn-cli.md) | `wb-design` 的 host/profile 混合 Stage、有界追问、artifact 累计、授权与专用 cleanup。 |
| [`contracts/ai-workbench-architecture.md`](contracts/ai-workbench-architecture.md) | Workbench 与外部 Go `sn-cli` 的 owner、存储和依赖边界。 |

## Frontmatter

设计正文使用以下当前字段：

```yaml
---
design_id: <slug>
design_type: <freeform>
scope: repo
project_id:
design_state: draft
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: YYYY-MM-DD
---
```

- `design_state`：`draft`、`approved`、`active` 或 `done`。
- `draft | approved | active` 只允许位于 `pending/`；`done` 只允许位于 `contracts/`。

## 写入与验证

新的普通讨论、判断、设计与规划由 `wb-plan` 完成；Workbench Skill 自身的设计与演进由 `wb-create-skill` 完成。两者都不会自动创建 legacy pending/contract lifecycle。历史文件只做只读证据检查，不存在 `wb-design` manager command。讨论过程、运行日志、任务摘要、上传 payload、缓存和 secret 不得进入根或项目设计目录。

```bash
.bin/agent_python fact-owner resolve --path documents/designs --json
```
