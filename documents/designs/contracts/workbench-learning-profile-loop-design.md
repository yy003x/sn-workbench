---
design_id: workbench-learning-profile-loop-design
design_type: technical-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---

# Workbench 学习与长期能力契约

## 结论

`wb-learning` 是 Agent 自我学习与提升的唯一 owner，也是 Workbench 自我学习的
用户入口与控制面。它扫描整个 repo 中已登记的可学习来源，负责
TaskRecord/current fact 复盘、确定性 signal gate、schema 化 candidate、受限
memory/insight 写入和 owner promotion 编排；长期资产仍由对应 owner 写入或验证。

闭环为：

```text
evidence -> gate -> synthesis -> candidate -> confirmation
  -> owner apply -> validation/readback -> TaskRecord resolution
  -> delete candidate
```

## 数据边界

| 数据 | 路径 / 载体 | Owner 与生命周期 |
| --- | --- | --- |
| ReviewResult | stdout / 进程内 JSON | 不落盘 |
| 当前候选 | `<project>/documents/learning/candidate.<scope>.<target>.<topic>-<hash>.md`（默认 baigong） | `wb-learning`；pending 保留，promoted/rejected 删除 |
| 当前学习资料 | `<project>/documents/learning/reference.*.md`（默认 baigong） | `wb-learning`；仍有效时保留 |
| Repo/project insight | `documents/insights/`、`<project>/documents/insights/` | `wb-learning`；确认后受限写 |
| Repo/project 稳定偏好 | `memory/preferences.md`、`<project>/memory/preferences.md` | `wb-learning`；确认后受限写 |
| Evidence/resolution | `history/tasks/**` | `wb-finalize`；Git tracked、脱敏、持久 |
| 活动事务/锁 | `runs/global/wb-learning/{active,state}/` | ignored；transaction `finish()` 后删除 |

评审快照、promotion sidecar、weekly archive、Provider transcript、原始图片、代码和 diff 不进入 learning 资产。

## 统一配置视图

`.bin/agent_python wb-learning config show --effective --json` 是统一 readback，但物理事实保持分层：

| 事实 | 唯一来源 |
| --- | --- |
| Repo 学习源、review window、signal threshold、candidate limit | `configs/learning.yaml` |
| Candidate/reference/insight/memory/evidence/run root | `configs/skills.yaml` |
| Target type、owner id/kind、支持 scope | `apps/agent/conf/learning-targets.json` |
| Manager/skill owner 与 readback | `apps/workspace/conf/managers.yaml`、`skills/index.json` |
| Review Stage 业务 contract 与 portable hints | `public/wb-learning/stages.yaml` |
| Headless generic quality、可选 override 与 fallback/progress | `public/wb-model/config/{profiles,overrides}.yaml` |
| 最终 executor/provider/model | 当前 Host 或 `wb-model` 解析后的 live `sn-cli` profile |
| Schedule enabled/实际 schedule/action/sources 与 command | `configs/schedule.yaml`、`apps/schedule/conf/task-bindings.json` |
| Candidate/review/promotion/resolution protocol | `apps/agent/conf/schemas/learning-*.schema.json` |

`configs/learning.yaml` 不保存目录、manager command、profile/provider/model、schedule、secret 或可关闭的确认门禁。Loader 遇到 owner、scope、路径、stage、schedule binding 或 schema 冲突时 fail closed。

默认学习源是 TaskRecord/resolution、contracts、rules、skills、configs、登记
outputs、scheduler、validation、lifecycle reports、insights、memory 和 knowledge
metadata。只有 canonical TaskRecord/resolution 进入 candidate gate；其它来源
只形成有界 metadata/usage observation 或 `lifecycle_handoff`，不能直接修改
长期资产，也不能授权 `wb-lifecycle` 移动或删除数据。

## Evidence gate

| Signal | 自动 candidate 条件 |
| --- | --- |
| `repeated_friction` | 至少 2 条独立 qualified evidence（非 historical 且非 insufficient） |
| `validated_success` | 至少 2 条独立成功任务，且至少一条 external_validated 或 user_confirmed validation（current_state 不单独满足 external 门禁） |
| `stable_method` | 至少 2 条独立任务且 contract 当前可回读时进入 preview；纯 contract 复用不自动生成 candidate |
| `stable_preference` | 仅 interactive 明确用户表达 |
| `explicit_request` | 仅 interactive 明确要求沉淀 |
| `routing_mismatch` | 至少 2 条用户明确 incorrect 的同类路由 |

Review 在裁剪窗口前全量派生 resolved fingerprint set，并在 signal cohort 中排除已被 `relations.supersedes_task_ids` 替代的 TaskRecord；superseded record 中已有 resolution 仍生效。Historical-only、单次 failure/success、缺失路由/反馈和 Agent 自评不足以自动写 candidate。Model 只负责 `wb-learning.review_synthesis` 的正文归纳；topic、scope、target、signal、fingerprint allowlist、候选上限与确认状态由本地代码校验。

Contract 引用是当前方法仍被复用的证据，不是新洞察本身。`stable_method` 达到重复次数后只作为 preview 观察；具体方法增量必须由用户明确表达，并通过 `explicit_request` 进入候选确认，scheduled review 不推断语义新颖性。

## Candidate 与 resolution

Candidate YAML frontmatter 保存 `candidate_id/topic_key/revision/scope/signal_types/target/evidence/confirmation/promotion/timestamps`；正文保存问题、证据、可迁移能力、不应迁移、目标、影响与验证。同 `topic_key + scope + target` 确定性 upsert；evidence 段在更新分支用合并后的 fingerprint 集合重渲染，保持正文与 frontmatter.evidence 一致。

Pending 时 `wb-finalize link-learning` 把 candidate id 写入 source TaskRecord。Promoted/rejected 时 `wb-finalize resolve-learning` 移除 pending ref，并按 fingerprint set 语义维护 `extensions.wb_learning.resolutions[]`。Resolution 只保存 fingerprint、candidate id、状态、portable target ref 和时间；不保存 prompt、正文或 diff。

无 canonical TaskRecord anchor、未确认、target owner 不可解析、readback/validation 失败或 TaskRecord resolution 不可写时，保留 candidate 并停止。

## 晋升 owner

| Target | Owner |
| --- | --- |
| `memory`、`insight` | `wb-learning` 受限 writer |
| `rule` | `wb-rules` |
| `skill`、`template` | `wb-create-skill` |
| `script`、`code`、`config` | `wb-work` |
| `knowledge` | knowledge manager；project scope only |

所有长期资产修改前必须用户明确确认精确 scope。Multi-project project asset 按 child handoff 保存 `pending|applied|validated`；全部 validated 前 candidate 不删除。

## Scheduler

`project: workbench` 的全局 `wb-governance-review` 每周一 04:00 调用：

```bash
.bin/agent_python wb-learning governance-review \
  --mode scheduled \
  --write-candidates \
  --json
```

它不受 `WB_SCHEDULE_SCOPE` 的项目启用集合限制，先按 repo 学习源生成
repo/scheduler/任务/登记产物治理报告，再按既有 learning gate 写 pending
candidate。它不能自行批准
candidate；仅对用户已批准且显式 `auto_apply: true` 的精确 scope 调用安全的
direct owner，并要求 dirty、validation 和 readback 全部通过。其它 target
保留 candidate 并输出 owner handoff。大小周刷新由 `lark-weekly-report`
在周五/周六触发时完成。

路由 coverage 与准确率分开计算：`routing_trace.status=recorded` 表示有可审计路由证据；confirmed accuracy 只以用户明确反馈的 `routing_quality=correct|incorrect` 为分母，`unknown|unavailable|not_applicable` 不视为成功或失败。预期来源和满足度同样分别统计，归纳预期不能冒充用户明确验收标准。

## 验证

```bash
.bin/agent_python wb-learning doctor --json
.bin/agent_python wb-learning review --mode interactive --days 30 --json
.bin/agent_python wb-finalize list-learning-resolutions --json
.bin/agent_python -m apps.agent.skill_execution validate
.bin/agent_python -m apps.schedule.cli doctor --json
.bin/agent_python -m apps.agent.skill_doctor lint
.bin/agent_python -m apps.agent.validation_selector \
  --repo <repo> run --file <task-owned-file>...
```
