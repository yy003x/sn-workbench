---
design_id: learning-control-plane-data-config
design_type: architecture
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---

# Workbench 自我学习控制面、数据与配置契约

## 结论

`wb-learning` 是 Agent 自我学习与提升的唯一 owner，也是 Workbench 自我学习的
用户入口与控制面。扫描范围覆盖整个 repo 中已登记的可学习来源；它负责
TaskRecord/current fact 复盘、确定性 signal gate、模型归纳、current candidate
生命周期、受限 memory/insight 写入和 owner promotion 编排。TaskRecord、
rules、skills/templates、script/code/config 与 knowledge 仍由对应 owner 写入
或验证。

完整闭环为：

```text
TaskRecord/current fact
  -> full resolution set
  -> review window + deterministic gate
  -> wb-learning.review_synthesis
  -> pending candidate upsert + TaskRecord link
  -> explicit confirmation
  -> owner apply + validation/readback
  -> TaskRecord resolution
  -> delete candidate
```

统一配置指一个 loader、一个 doctor 和一个 effective view，不指一个巨型物理配置文件。

## 数据与生命周期

| 数据 | 路径 / 载体 | Owner | Git 与生命周期 |
| --- | --- | --- | --- |
| ReviewResult | stdout / 进程内 JSON | `wb-learning` | 不落盘；字段由 `learning-review-result.schema.json` 约束 |
| Governance report | `outputs/wb-governance-review/YYYY-Www/{report.md,result.json}` | `wb-learning` 编排 | 当前周期交付物；只保存脱敏诊断摘要、登记输出 inventory 与建议 |
| Current candidate | `<project>/documents/learning/candidate.<scope>.<target>.<topic>-<hash>.md`（默认 baigong） | `wb-learning` | tracked；仅保存当前 pending 状态，promoted/rejected 后删除 |
| Learning reference | `<project>/documents/learning/reference.*.md`（默认 baigong） | `wb-learning` | tracked；只保留当前仍有效的学习资料 |
| Repo insight | `documents/insights/` | `wb-learning` | tracked；用户确认后受限写入 |
| Project insight | `<project>/documents/insights/` | `wb-learning` | tracked；按 project scope 解析 |
| Repo 稳定偏好 | `memory/preferences.md` | `wb-learning` | tracked；只接受明确偏好或经验证的稳定信号 |
| Project 稳定偏好 | `<project>/memory/preferences.md` | `wb-learning` | tracked；不得提升成 repo 偏好 |
| Evidence 与 resolution | `history/tasks/**` | `wb-finalize` | tracked；脱敏 TaskRecord 是唯一任务级语义事实源 |
| PromotionPlan | stdout / 进程内 JSON | `wb-learning` | 不落独立 sidecar；multi-project child 进度保存在 candidate |
| 活动事务与锁 | `runs/global/wb-learning/{active,state}/` | `wb-learning` | ignored；事务完成后删除 active run，仅保留本机锁 |

Learning 不保存 review snapshot、weekly archive、promotion archive、Provider transcript、完整对话、原始图片、代码或 diff。长期追溯由 TaskRecord resolution、目标资产和 Git 共同提供。

## 配置分层

| 事实 | 唯一事实源 |
| --- | --- |
| Repo 学习源开关、review window、signal threshold、candidate 上限 | `configs/learning.yaml` |
| Candidate/reference/insight/memory/evidence/run root | `configs/skills.yaml` |
| Target type、owner kind/id、支持 scope | `apps/agent/conf/learning-targets.json` |
| Candidate/review/promotion/resolution 协议 | `apps/agent/conf/schemas/learning-*.schema.json` |
| TaskRecord learning extension | `apps/agent/conf/task-record/v2.schema.json` 与 `wb-finalize` validator |
| Manager entrypoint/readback | `apps/workspace/conf/managers.yaml` |
| 可委托 skill 与 contract path | 生成索引 `skills/index.json` |
| Review Stage 业务 contract 与 portable hints | `workbench/wb-learning/stages.yaml` |
| Headless generic quality、可选 override 与 fallback/progress | `workbench/wb-model/config/{profiles,overrides}.yaml` |
| 最终 executor/provider/model | 当前 Host 或 `wb-model` 解析后的 live `sn-cli` profile；仓库不复制 provider |
| Schedule enabled/实际 schedule/action/sources | `configs/schedule.yaml` |
| Schedule command/trigger binding | `apps/schedule/conf/task-bindings.json` |
| Project id 与项目差异 | `configs/projects/*.yaml` |
| 确认、安全与 owner 约束 | `rules/core-safety.md`、`rules/od-learning.md` |

`configs/learning.yaml` 只包含：

```yaml
sources:
  task_records: true
  repository_contracts: true
  rules: true
  skills: true
  configs: true
  registered_outputs: true
  scheduler: true
  validation: true
  lifecycle_reports: true
  insights: true
  memory: true
  knowledge_metadata: true

review:
  interactive_window_days: 30
  scheduled_window_days: 7
  max_task_records: 500
signals:
  repeated_friction_min_count: 2
  validated_success_min_count: 2
  stable_method_min_count: 2
candidates:
  max_per_run: 5
  max_evidence_refs: 20
```

第一阶段不加载 `configs/local/learning.yaml`。目录、owner、manager command、profile/provider/model、schedule、secret 和可关闭的确认开关不得写入该文件。三个重复信号阈值的 machine 下限均为 2，配置只能收紧，不能允许单次 signal 自动生成候选。`stable_method_min_count` 只控制重复 contract 观察进入 preview 的最低次数，不把 contract 引用升级成新洞察。

`task_records` 包含 canonical TaskRecord 与 learning resolution，是自动
candidate 的唯一 anchor。其余 11 类来源只形成有界 metadata、状态统计、
usage observation 或 `lifecycle_handoff`，不复制正文，也不进入模型 candidate
synthesis。顶层 symlink、仓库外路径、`configs/local`、敏感命名配置、Provider
transcript、原始 session 和 scheduler 日志正文 fail closed 或不读取。

统一 readback：

```bash
.bin/agent_python wb-learning config show --effective --json
.bin/agent_python wb-learning doctor --json
```

Effective JSON 展开 `policy`、`paths`、`targets`、`model_stages`、`schedule`、
`sources[]` fingerprint 与不可配置的 `invariants[]`。Target registry 不复制路径、
命令或 profile；loader 必须反查 `configs/skills.yaml`、manager registry 与
skill index。Owner、scope、路径、stage、binding 或 schema 冲突时 fail closed。

## Evidence 与 signal gate

Review 先从全量 TaskRecord 派生 resolved fingerprint set，再排除被 `relations.supersedes_task_ids` 指向的旧 TaskRecord，最后应用 project、时间窗口和 `max_task_records` 裁剪。Superseded record 不再贡献 signal，但其中已有 resolution 仍参与全量 resolved set。裁剪按 `finalized_at + task_id` 确定性排序，并返回 input/used/discarded 统计；resolution set 不受裁剪影响。

| Signal | 自动 candidate 门禁 |
| --- | --- |
| `repeated_friction` | 至少 2 条独立 qualified evidence（非 historical 且非 insufficient） |
| `validated_success` | 至少 2 条独立成功任务，且至少一条 external_validated 或 user_confirmed validation（current_state 不单独满足 external 门禁） |
| `stable_method` | 至少 2 条独立任务且 contract 当前可回读时进入 preview；纯 contract 复用不自动生成 candidate |
| `stable_preference` | 仅 interactive 明确用户表达；没有 TaskRecord anchor 时只预览 |
| `explicit_request` | 仅 interactive 明确请求；没有 TaskRecord anchor 时只预览 |
| `routing_mismatch` | 至少 2 条用户明确标记 incorrect 的同类路由 |

Historical-only、用户沉默、单次成功/失败、缺失路由/反馈和 Agent 自评不能自动写 candidate。Scheduled candidate 第一阶段必须全部引用 canonical TaskRecord。

Contract 引用只证明现有方法仍在使用，不能单独证明出现了 contract 之外的新方法。需要沉淀具体方法增量时，由用户明确表达并以 `explicit_request` 进入候选确认，scheduled review 不做语义新颖性推断。

模型只通过 `wb-model --stage wb-learning.review_synthesis` 归纳 candidate 正文。模型输入只包含 gate 后的结构化 claim、scope、target 和 fingerprint allowlist；本地代码重新校验 topic、scope、target、signal、evidence、candidate 上限和敏感内容。模型不得确认用户授权、选择任意路径或写长期资产。

## Candidate 与 resolution

Candidate frontmatter 保存：

- `candidate_id`、`topic_key`、`revision`、`scope`、`signal_types`；
- `target.type` 与 `evidence[] = {ref,fingerprint,signal,quality}`；
- `confirmation.status|scope|approved_at|auto_apply`；
- `promotion.children[]`；
- `created_at`、`updated_at`。

正文固定包含问题、证据、可迁移能力、不应迁移、晋升目标、影响范围和验证。同 `topic_key + scope + target` 确定性 upsert，合并 fingerprint 并递增 revision；evidence 段在更新分支用合并后的 fingerprint 集合重渲染，保持正文与 frontmatter.evidence 一致；target/scope 冲突不得静默合并。旧 heading-only candidate 只读报错并要求显式迁移。

Candidate 创建后，`wb-finalize link-learning` 将 candidate id 写入所有 source TaskRecord。最终 promoted/rejected 时，`wb-finalize resolve-learning` 移除 pending ref，并按 fingerprint set 语义维护：

```json
{
  "extensions": {
    "wb_learning": {
      "schema_version": 1,
      "resolutions": [
        {
          "fingerprint": "sha256:...",
          "candidate_id": "lc-...",
          "status": "promoted",
          "target_ref": "documents/insights/example.md",
          "resolved_at": "2026-07-27T12:00:00+08:00"
        }
      ]
    }
  }
}
```

Resolution 不保存 prompt、candidate 正文或 diff。无 canonical TaskRecord anchor、TaskRecord 有非 learning 脏改、resolution 不可原子写或 target validation 失败时，保留 candidate 并停止。

## Scope 与晋升 owner

- `repo`：`project_ids=[]`，写 repo 资产。
- `project`：必须且只能包含一个已登记 project id。
- `multi_project`：至少两个 project id；项目型目标按 child handoff 保存 `pending|applied|validated`，全部 validated 前 candidate 保留。
- `knowledge`：只允许 project scope。
- `memory`：只允许 repo 或单 project scope。

| Target | Apply / readback owner |
| --- | --- |
| `memory`、`insight` | `wb-learning` 固定 root 的受限 writer |
| `rule` | `wb-rules` |
| `skill`、`template` | `wb-create-skill` |
| `script`、`code`、`config` | `wb-work` |
| `knowledge` | knowledge manager |

`candidate approve` 只记录精确 scope 的用户确认，不立即执行长期写入；
`--auto-apply` 额外允许后续 governance scheduled run 处理该精确 scope。
`promotion plan` 只读解析 owner 与 children。Direct target 由 `wb-learning`
写后回读；delegated target 由对应 owner 实施，`promotion complete` 校验
target/validation ref 并运行 owner readback。只有 readback、validation 和
所有 TaskRecord resolution 成功后才删除 candidate。

## Scheduler 与兼容面

全局 `project: workbench` job `wb-governance-review` 每周一 04:00 执行：

```bash
.bin/agent_python wb-learning governance-review \
  --mode scheduled \
  --write-candidates \
  --json
```

该 job 不受 `WB_SCHEDULE_SCOPE` 影响，按 `configs/learning.yaml#sources`
统一检查 repo 当前 contract/rule/skill/config metadata、scheduler/validation
状态、lifecycle report、insight/memory/knowledge metadata、最近 7 天
TaskRecord、登记 skill 输出及 learning signal，写治理报告并
最多生成受 gate 约束的 pending candidate。它不能批准 candidate；只有已经由
用户批准、`auto_apply: true`、精确 scope、direct owner、dirty/sensitive/
validation/readback 全部通过的 candidate 才可自动晋升。delegated target
只输出 handoff 并保留 candidate。大小周状态刷新已经并入
`lark-weekly-report`。

旧 `wb-learning.weekly_candidate_review` stage 与 Lark learning 配置已在新 job 首次真实 smoke、旧调用点清零和 doctor 通过后删除。`task-review`、`new-candidate`、`resolve`、`list`、`check` 暂保留 deprecated CLI 兼容面，但调用 canonical candidate/TaskRecord 实现，不形成第二套数据模型。

## Manager CLI

```bash
.bin/agent_python wb-learning status --json
.bin/agent_python wb-learning config show --effective --json
.bin/agent_python wb-learning review --mode interactive --days 30 --json
.bin/agent_python wb-learning review --mode scheduled --write-candidates --json
.bin/agent_python wb-learning governance-review --mode scheduled --dry-run --json
.bin/agent_python wb-learning candidate list --json
.bin/agent_python wb-learning candidate show --id <candidate-id> --json
.bin/agent_python wb-learning candidate upsert --input <candidate-draft.json>
.bin/agent_python wb-learning candidate approve --id <candidate-id> --scope repo [--auto-apply]
.bin/agent_python wb-learning candidate resolve --id <candidate-id> --decision rejected
.bin/agent_python wb-learning promotion plan --id <candidate-id> --json
.bin/agent_python wb-learning promotion complete \
  --id <candidate-id> \
  --target-ref <workspace-relative-path> \
  --validation-ref <workspace-relative-evidence-path>
.bin/agent_python wb-learning doctor --json
```

Interactive review 默认只预览；只有显式 `--write-candidates` 才写。`candidate upsert --input` 接受严格 JSON object，未知或缺失字段 fail closed。Multi-project promotion 每次用根参数 `--project <project-id>` 完成一个 child。

## 安全不变量

- 长期资产晋升必须获得用户明确确认；scheduled/model 不得代替确认，
  `auto_apply` 也只能在批准时由用户显式给出。
- Candidate、reference、insight、memory 和 delegated target 只能使用配置解析的 workspace-relative root。
- 写入前执行路径 allowlist、敏感信息拒绝、Git 脏文件检查、锁、原子替换和写后回读。
- Candidate lock 与 TaskRecord lock 的嵌套顺序固定为 learning -> finalize。
- `wb-learning` 不直接写 TaskRecord，不绕过 target owner，不把 project fact 提升为 repo memory。
- Model/scheduler/本机配置不能弱化 threshold、确认、no-transcript 或 owner 门禁。

## 验证

当前实现至少由以下入口验证：

```bash
.bin/agent_python wb-learning config show --effective --json
.bin/agent_python wb-learning doctor --json
.bin/agent_python wb-learning check
.bin/agent_python wb-finalize doctor
.bin/agent_python wb-finalize list-learning-resolutions --json
.bin/agent_python -m apps.agent.skill_execution validate
.bin/agent_python -m apps.workspace.write_policy doctor --json
.bin/agent_python -m apps.workspace.fact_owner doctor --json
.bin/agent_python -m apps.schedule.cli doctor --json
.bin/agent_python -m apps.agent.skill_index --check
.bin/agent_python -m apps.agent.skill_doctor lint
```

定向测试覆盖配置冲突、全量 resolution、六类 signal、deterministic truncation、模型 allowlist、same-topic upsert、approval、owner readback、multi-project resume、TaskRecord owner API、敏感信息/路径/脏文件拦截、scheduler gate 和 Lark 解耦。普通改动按 `validation_selector` 的 task-owned 文件结果运行，不默认升级为 whole-repo quick check。
