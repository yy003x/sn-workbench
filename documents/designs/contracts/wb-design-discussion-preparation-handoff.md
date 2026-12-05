---
design_id: wb-design-discussion-preparation-handoff
design_type: skill-workflow-contract
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-21
---

# wb-design 讨论、准备与实施交接闭环

> 历史契约：`wb-design` 已退役。本文件仅保留迁移审计；当前 Skill、Stage 与 execution
> extension 事实以 `configs/skills.yaml`、各 Source 的 `stages.yaml` 和
> `documents/designs/contracts/workbench-model-stage-contract.md` 为准。

## 结论

`wb-design` 采用“需求定义 → 架构设计 → 独立审查 → 设计确认与落地步骤 → 实现核验与契约收敛”的五阶段闭环。准备阶段只收集和压缩上下文，不提前输出方案；“把方案写下来”只授权生成 `pending` 设计，不授权 `wb-work` 实施。

## 目标与非目标

- 目标：支持渐进讨论、自主补证、用户偏好融合、有界批次澄清、深度设计、人工或自动交接，以及实现后的契约收敛。
- 目标：让回复保持短小；完整设计只在用户要求写入设计文件时输出一次，供二次确认。
- 非目标：新增通用 Workflow Runtime、并行 Manifest 或新的全局授权枚举。
- 非目标：由本契约创建或修改 `~/.sn` 中的 live profile。

## 当前事实

- `wb-design` 通过专用 controller 提供 `start`、`clarify`、`answer`、`add-evidence`、`design`、`confirm`、`align`、`apply-align` 和精确 `repair`；`plan-path`、`list`、`doctor` 保持只读。
- 准备阶段先调用事实 owner 自主补证，只在必要时提出一批最多三个问题，不输出 `Proposed Plan`、选项表或完整任务地图。
- `DesignStore` 只接受四种合法设计持久状态，并在 identity lock 下执行 CAS、原子写、readback 和状态转换；公开入口不提供任意 `new`、`set-status` 或 `promote` 写操作。
- `interaction_mode=proposal-only` 允许用户明确要求的 owner-managed pending/draft 写入，但不授权实现、当前 contract 晋升或 Git 交付。
- `wb-work` 消费已确认 handoff，返回实际变更和验证证据；当前 contract 仍由 `wb-design align` 维护。
- `contract-audit` 逐份把当前 contract 条款映射到 source、loader、schema、配置、公开入口和测试；`doctor` 拒绝 contract 中的非当前演进信息、未闭合计划和偏离说明章节。
- `configs/skills-execution.yaml` 只登记 headless 的 `wb-design.review=sn_cli/profile/cc`；Codex/Claude
  交互式阶段使用闭合 `host_task`，不依赖默认配置或 `sn-cli`。clarify、design、plan 与 align 为
  `subagent_preferred`，review 为 `subagent_required/independent_reviewer`。

## 设计

### 生命周期

```text
define → clarify? → ready
→ design → review → confirm
→ plan → planned
→ execute? → align? → update?
→ done | blocked
```

- workflow 状态只写入 `runs/global/wb-design/active/<run-id>/workflow-state.json`，不扩展通用 Workflow schema。
- 准备门禁要求目标、范围、关键事实、约束、验收和授权边界已闭合；能从事实源获得的信息不得询问用户。
- 只在剩余未知项会改变方案、范围、风险或验收时追问。默认最多三批、每批最多三个问题；用户插入的新问题不消耗批次，也不替换当前未回答问题。
- 仓库证据先完成一次初始取证，必要时最多补证两次；仍不闭合时停止设计，不用假设补齐。

### 准备与讨论

1. 先吸收当前对话、已有任务上下文和用户已经确认的决定。
2. 仓库事实交给 `wb-repo` 补齐；外部当前事实交给 `wb-research`；目标知识源交给 `wb-knowledge`。
3. 用户偏好按“当轮明确要求 → 项目规则/当前契约 → 已确认长期偏好 → 近期任务记录信号 → 推断”排序；推断不得升级为事实。
4. 准备阶段的回复只包含当前共识、已补事实、剩余阻塞项和下一步，不输出选项、推荐架构或实现计划；部分回答只关闭对应问题。
5. 默认不落盘讨论过程；用户明确要求记录讨论时，只写一屏内的 preparation brief，不复制完整对话。

### 深度设计与授权

- `ready` 后才调用 host `wb-design.design`；controller 原位写同一 pending。交互式 review 由全新
  `independent_reviewer` subagent 完成，headless 才以隔离 `sn-cli exec cc` 调用 review。
  `revise` 回到 design，最多 3 轮；第三轮仍需修改时记录
  `review_exhausted` 并保留 findings，继续需独立记录 `proceed_with_findings`；`blocked` 表示缺权威事实，不自动通过。
- “把方案写下来”允许创建或原位更新 owner 管理的 `pending` 设计文档，仍属于
  `proposal-only`，不构成实施授权，也不 fork 设计版本。
- 写入 `pending` 后，回复展示设计摘要、路径和关键决策，等待二次确认。
- review 通过且用户确认设计后总是生成 implementation plan；只有用户明确要求“实现 / 落地 /
  按方案执行”时才进入 `design_state=active` 并交给 `wb-work`。review 状态不产生实施授权。
- `auto_handoff` 仅表示用户已明确授权在设计确认后连续交给 `wb-work`。准备阶段已确认且范围绑定的高风险操作可继续执行；出现新的高风险范围、范围变化或新分叉时才停止确认。

### 持久状态组合

| `design_state` | 含义 |
| --- | --- |
| `draft` | 方案已写入 `pending/`，尚未确认 |
| `approved` | 方案已确认，已生成或正在生成 handoff |
| `active` | `wb-work` 正在实施 |
| `done` | 实现已核验并位于 `contracts/` 的当前契约 |

状态与目录不匹配均非法。`DesignStore.promote_aligned` 只能把 `active` 收敛为 `done`，并同步单文件或全部 phase frontmatter。

### Owner 交接

```text
wb-design clarify
→ wb-design design
→ wb-design review（最多三轮，原位修改）
→ confirm
→ wb-design plan
→ wb-work implement/validate
→ wb-repo review（按风险）
→ wb-design align
→ update/apply-align
→ wb-finalize
```

- `handoff-plan` 必须包含设计路径、确认状态、按依赖排序的步骤、task-owned 文件、验证命令和停止条件。
- `wb-work` 不修改设计角色；完成实现和验证后把证据交回 `wb-design`。
- `wb-design` 回读实际 diff/tests，通过 align 给出收敛建议并进入
  `update`；建议原位应用并通过 CAS/readback 后才由 `DesignStore` 晋升 contract。

### Model 边界

- Codex/Claude 交互式阶段由 controller 返回闭合 prompt、delegation contract 与 content digest；
  每次使用全新 subagent，clarify、design、plan 与 align 仅在启动前确认 subagent 不可用时允许
  主线程 fallback。revision、artifact context、executor 或 digest 不合规时拒绝结果。
- 交互式 review 必须由注入 `independent_reviewer` role 的全新 subagent 完成，不允许设计主线程
  自审。headless review 才通过 `wb-model --stage wb-design.review` 调用 `sn-cli exec cc`；controller
  用 live `profile show` 验证 Claude profile，并以隔离 HOME、`dontAsk` 只读 settings 和 macOS
  `sandbox-exec` 在 OS 层拒绝仓库写入；无法证明时 fail closed。
- 后续 Stage 必须携带此前 canonical artifact 引用与 digest。controller 只保存结构化 artifact 与完成执行摘要，不保存 Provider transcript、组装 prompt、stdout/stderr 或 Session/Run receipt。
- review 调用失败不消费 round、不跳过审查，保持当前 pending 可显式重试；design 只在
  review `revise` 后进入下一轮，已成功 Stage 不为随机改进而重复执行。

### 运行态与清理

- 活动状态位于 `runs/global/wb-design/active/<run-id>/`，正式设计只位于 `documents/designs/pending/` 或 `documents/designs/contracts/`。
- terminal finish 后删除活动目录；若通用 RunJournal 清理残留，controller 在 `runs/global/wb-design/state/cleanup-repair/<run-id>.json` 写专用 marker，并阻止同一 DesignIdentity 新开 run。
- `repair` 默认只 preview；`--write` 只校验并删除 marker 指向的精确 canonical run，不扫描或清理兄弟 run。

### Contract 审查

- 功能一致性必须对照机器事实源，不使用相邻 contract 互相证明。
- implemented contract 只保留当前有效行为、owner、数据、边界和验证；非当前演进信息、待实现能力和未闭合方案不进入正文。
- 只服务单个客户端、设备、本机 profile、临时入口或一次性事件的偏离项不写入 contract；审查结果中单独列出并决定删除、归一、下沉 owner 协议或等待用户决策。
- 晋升前必须清除 pending 阶段的未决章节并通过 current-only 内容门禁。

## 当前实现

- Workflow 与 prompt：`workbench/wb-design/`。
- 实施返回边界：`public/wb-work/SKILL.md`。
- pending 授权语义：Host 侧 `apps/agent/chat_router.py` 与 `rules/core-safety.md`。
- workflow controller：`apps/agent/design_controller.py`。
- 持久状态与 Store：`apps/agent/design_manager.py`。
- Contract 审查标准：`workbench/wb-design/references/contract-audit.md`。
- 状态、phase 和路由回归：`apps/agent/tests/test_design_manager_status.py`、`apps/agent/tests/test_chat_router.py`。
- 跨 skill 当前契约：`documents/designs/contracts/workbench-skill-role-contract.md`、`documents/designs/contracts/workbench-workflow-contract.md`。

## 验证

```bash
.bin/agent_python -m unittest apps.agent.tests.test_design_controller apps.agent.tests.test_design_manager_status
.bin/agent_python -m unittest apps.agent.tests.test_chat_router
.bin/agent_python -m apps.agent.skill_doctor lint
.bin/agent_python wb-design doctor --json
.bin/agent_python -m apps.agent.skill_execution validate
.bin/agent_python -m apps.agent.skill_execution resolve --stage wb-design.clarify --json
.bin/agent_python -m apps.agent.skill_execution resolve --stage wb-design.design --json
.bin/agent_python -m apps.agent.skill_execution resolve --stage wb-design.review --json
.bin/agent_python -m apps.agent.skill_execution resolve --stage wb-design.plan --json
.bin/agent_python -m apps.agent.skill_execution resolve --stage wb-design.align --json
.bin/agent_python -m apps.agent.validation_selector --repo <repo> run --file <task-owned-file>...
```
