---
design_id: workbench-task-history-contract-design
design_type: lifecycle-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-07-27
---

# Workbench TaskRecord 与反馈闭环契约

## 结论

`wb-finalize` 在每个实质任务收尾时生成一条 Workbench 自有的 TaskRecord，用于随仓库延续任务语义、统计任务成功/失败、解释关键决策并收集用户反馈。该能力完全位于 `ai-workbench`，不修改、不调用、不读取 `sn-cli` 的 Session/History 存储。

TaskRecord 是 Git 同步的任务级语义快照，不是 TUI transcript：只保留确定性脱敏后的用户文本原指令或图片解析内容、实际使用的 skill 及 `why/what/how`、精细结果摘要、便携 Git 证据、Git 无法表达的决策/约束/契约、验证、风险和用户反馈。

## 目标与非目标

目标：

- 从任何能触发本仓 skill 的 Agent 入口获得一致的任务级记录。
- 让不同工作区仅依赖仓库 TaskRecord 与 Git 即可理解已完成任务的目标、结果、代码落点和非 Git 契约。
- 将用户预期、路由轨迹、Agent 客观判断、用户报告完成度、满意度和路由质量分开保存。
- `success` 默认闭环且只提供一句可选的问题补充提示；非成功或无法判断时才追问一次。
- 用户后续报告问题时更新同一任务，并派生当前有效结果，不覆盖最初的 Agent 证据判断。
- 为 `wb-learning` 提供可聚合、可定位、不过度复制原文的预期、路由与结果证据。

非目标：

- 不捕获每一句 turn、tool event、stdout/stderr 或 Provider transcript。
- 不替代 Agent TUI 或 Runtime 自有的会话与执行存储。
- 不保存原始图片、附件副本、base64、代码、diff 或完整命令日志。
- 不承诺从 TaskRecord 复原完整历史对话或隐式思维链。
- 不让单次失败或不满意自动修改 memory、rules、skills 或 scripts。
- 不自动提交、push、发布或删除用户产物。

## Owner 与落点

| 数据 | 路径 | Owner | Git |
| --- | --- | --- | --- |
| TaskRecord | `history/tasks/<project|global>/YYYY-MM-DD/<task-id>.json` | `wb-finalize` | tracked，canonical snapshot |
| 并发写锁 | `runs/global/wb-finalize/state/.task-history.lock` | `wb-finalize` | ignored，仅本机运行时协调 |
| 写入事务 | `runs/global/wb-finalize/active/<run-id>/` | `wb.workspace.run_journal` | ignored，`finish()` 删除 |
| 当前学习候选 | `documents/learning/` | `wb-learning` | tracked |

`history/README.md` 与 `history/tasks/**` 随当前仓库提交；仓库访问控制同时成为 TaskRecord 的保密边界。`configs/skills.yaml` 中的 `wb-finalize` 条目与 workspace path registry 共同确定写入根，manager 固定数据来自 `apps/workspace/conf/managers.yaml`。

## 数据模型

TaskRecord 当前唯一格式为 `schema_version=2`：

- 身份：`task_id`、`project_id`、`title`、`goal`、时间戳。
- 范围：`scope.kind|primary_project_id|project_ids`，支持 global、单项目和多项目任务。
- 分类与关联：`classification.task_type|tags`，以及 `relations.parent_task_id|related_task_ids|supersedes_task_ids`。
- 输入：`original_inputs[] = {sequence,kind,text,redaction_applied}`；允许值由当前 V2 schema 约束。
- 预期：`expectation.summary|source|acceptance_criteria|expected_artifacts|authorization_scope|assessment`；明确区分用户原话、由目标归纳和不可得。
- 路由：`routing_trace.status|entries|final_owner`；entries 保存实际 decision、owner、source、score/margin、连续性、追问和缺失上下文，没有证据时不反推。
- 过程：`execution_process.steps[] = {sequence,skill,why,what,how,status,result}` 与 `attempts[]`。
- 结果：`agent_assessment` 与结构化 `execution_result.artifacts|changed_files|validations|risks|next_steps`。
- 证据质量：`evidence_quality.source|input_completeness|validation|notes`，区分来源、输入完整度和验证状态，防止摘要或派生证据被误当作原生完整事实。
- Git 证据：`git_evidence.status|repositories[]`；只保存便携仓库/文件路径、branch、base/result/related commit 与 `working_tree|committed|pushed` 交付状态；产出提交和仅用于溯源的关联提交不得混淆。
- 决策上下文：`decision_context.decisions|constraints|contracts`；记录关键结论、可审计理由、未采用方案和契约引用，不记录思维链。
- 用户反馈：`user_feedback.status|completion|satisfaction|routing_quality|expected_skill|comment|responses|resolution`；`not_applicable` 只关闭不可操作 pending，不代表收到用户反馈。
- 当前有效结果：`effective_outcome` 由 `agent_assessment` 和 `user_feedback` 确定性派生，只出现在 list/review/feedback 视图，不作为第四份事实写回 TaskRecord。
- 学习信号：`learning_signal.needs_review|reasons|candidate_refs|insight_refs`；candidate pending 时由 `wb-finalize link-learning` 维护引用。
- 扩展：`extensions.wb_learning = {schema_version,resolutions[]}` 由 `wb-finalize resolve-learning` 按 fingerprint set 语义维护；其他扩展仍需命名空间化。
- 来源与安全：`provenance` 的 cwd 优先使用 workspace-relative 或 `~/...` home-relative，并标记 `task_semantic_snapshot`；`safety` 标记脱敏。

Canonical record 使用“一任务一 JSON”，因为反馈需要更新同一任务并做独立 schema 校验、原子替换和定向读取；JSONL 只用于追加事件流，不用于 TaskRecord。record/show/list/review/feedback/resolve-pending/doctor 统一读取 V2。

状态集合：

- Agent：`success|partial|failed|blocked|unknown`。
- 用户完成度：`completed|partial|not_completed|unknown`。
- 用户满意度：`satisfied|partial|unsatisfied|unknown`。
- 生命周期：`pending_feedback|closed`。

预期、路由、Agent 判断、用户完成度和满意度不互相覆盖。Agent 判断成功但用户报告问题时，保留冲突作为高价值学习信号，同时把派生的 `effective_outcome` 从 `success` 降为 `partial` 或 `failed`。用户确认路由错误时独立记录期望 owner，不改写 execution process。

## 追问状态机

```text
validated task
  -> wb-finalize record
      -> assessment=success -> closed + "如有问题，请直接补充。"
          -> later issue feedback by task_id -> same JSON updated + effective outcome downgraded
      -> assessment=partial|failed|blocked|unknown -> pending_feedback
          -> "请补充未完成、未解决或不满意的地方。"
          -> user reply -> same JSON updated -> closed
          -> historical backfill -> not_applicable -> closed
          -> closed successful follow-up -> not_applicable + related task -> closed
```

成功任务不进入 pending；未回复即保持 `success`，但沉默不补写用户确认。后续问题通过明确 `task_id` 更新已关闭记录：`completion=partial` 或 `satisfaction=partial` 时有效结果为 `partial`，`completion=not_completed` 或 `satisfaction=unsatisfied` 时为 `failed`。路由反馈可独立更新 `routing_quality` 与 `expected_skill`。canonical pending 集合始终从非成功/未决 TaskRecord 即时派生，不保存缓存或第二事实源。只有带 tag 的历史回填，或另一条已关闭且有效结果成功的 TaskRecord，才能通过 `resolve-pending` 写入结构化 resolution 并关闭；原始评估保持不变，用户反馈维度保持 `unknown`。若无法唯一定位任务，manager 必须要求 `task_id`，不得静默选择最近任务。用户只回答其中一个维度时，其余字段保留 `unknown`。

## 路由与预期采集

`wb-chat` 通过 `[[WORKBENCH_ROUTE_V1]]` envelope 传递路由结果和用户原文。`wb-finalize` 解包后把用户原文写入 `original_inputs`，把已存在的路由字段写入 `routing_trace`；路由不计作 execution step。没有 envelope 时使用 `unavailable|not_applicable`。用户明确表达的预期使用 `source=explicit`，仅由任务目标归纳时使用 `derived_from_goal`，无法确认时使用 `unavailable`。

`repair` 对当前 TaskRecord 执行可重复的 Schema 与生命周期规范化：默认只预览，`--write` 才在同一锁内逐条原子写入；保留 `created_at|updated_at|closed_at|received_at`，不补造路由、用户反馈、验收证据或执行步骤。

## 学习消费与 resolution

`wb-learning review` 将记录拆为 `current_native`、`historical_backfill` 与 `other` cohort；当前质量判断以原生 current evidence 为主，顶层聚合只用于全貌。它聚合预期、验收、路由 coverage/confirmed accuracy、Agent assessment、用户 completion/satisfaction、Git/validator/current contract 与 learning reason，不输出 `original_inputs`。

Candidate pending 与终态处理通过 `wb-finalize` owner API：

```text
link-learning
  -> learning_signal.candidate_refs += candidate_id

resolve-learning
  -> learning_signal.candidate_refs -= candidate_id
  -> extensions.wb_learning.resolutions[fingerprint] = current resolution

list-learning-resolutions
  -> scan all history/tasks/** -> resolved fingerprint set
```

Resolution 最小字段为 `fingerprint/candidate_id/status/target_ref/resolved_at`。`promoted` 要求 portable workspace-relative target ref；`rejected` 的 target ref 必须为 null。它不保存 prompt、candidate 正文、diff、用户身份或事件历史。`list-learning-resolutions` 始终扫描完整 TaskRecord 集合，不受 review window、project filter 或 candidate 上限裁剪，也不落盘缓存。

Learning namespace 更新在同一 TaskRecord 锁内原子完成，只允许改变 `learning_signal.candidate_refs`、`extensions.wb_learning` 与 `updated_at`；检测到其他未提交 TaskRecord 改动时停止。`wb-learning` 不直接写 JSON。

`routing_trace.status=unavailable|not_applicable` 和 `routing_quality=unknown` 不进入路由正确率分母。长期能力晋升执行“evidence gate → candidate → 用户确认 → owner apply → validation/readback → resolution”的门禁。

## 安全

- 写前对常见 token、key、JWT、Authorization、cookie 和 webhook URL 做确定性脱敏。
- Agent 只选择当前任务相关用户输入；已知敏感内容先剔除，正则不是泄密免责机制。
- 图片输入只保存实际解析内容，不保存原图、临时文件或可还原载荷。
- 不保存完整会话、工具日志、命令事件流、代码副本、Provider 输出或 `~/.sn` 数据。
- `history/` 只保留进入 Git 的 TaskRecord 快照，因此不得把“仅在本机”当作安全兜底；并发写锁位于 ignored 的 `runs/global/wb-finalize/state/`。
- 缺少原始输入、路由、预期、验证、Git commit 或决策证据时必须使用对应的不可得或未评估状态，不得补造。

## 验证

```bash
.bin/agent_python -m unittest apps.agent.tests.test_finalize -v
.bin/agent_python wb-finalize doctor
.bin/agent_python wb-learning task-review --days 30
.bin/agent_python wb-finalize list-learning-resolutions --json
.bin/agent_python -m apps.workspace.write_policy doctor --json
.bin/agent_python -m apps.workspace.fact_owner doctor --json
.bin/agent_python -m apps.agent.validation_selector \
  --repo <repo> run --file <task-owned-file>...
```
