# Workbench Task History

`history/` 是 `wb-finalize` 拥有、随当前仓库 Git 同步的任务级语义快照，不是 TUI transcript、Provider 日志或 `sn-cli` Session/History 的副本。完整会话与执行路径仍由 `~/.sn`、`~/.codex`、`~/.claude` 等 Runtime/Provider 目录管理。

目录：

- `tasks/<project-id|global>/YYYY-MM-DD/<task-id>.json`：进入 Git 的 canonical TaskRecord；保存安全脱敏后的用户文本原指令、图片解析内容、预期、可得路由轨迹、执行与结果摘要、Git 证据引用，以及 Git 无法表达的决策、约束和契约。

pending 视图每次直接从 canonical TaskRecord 的 `lifecycle_status=pending_feedback` 派生，只表示当前仍可操作、需要用户补充的任务，不在 `history/` 保存缓存。本机并发锁位于 `runs/global/wb-finalize/state/.task-history.lock`。

当前唯一格式是 TaskRecord V2：

- `scope` 支持 `global`、单项目和多项目。
- `classification` 与 `relations` 支持任务分类和跨任务关联。
- `original_inputs[].kind` 区分用户文本与图片解析内容；不保存路由 envelope、图片、base64 或附件副本。
- `expectation` 分开保存用户预期来源、验收条件、预期产物、授权范围和满足度。
- `routing_trace` 保存实际可得的 decision、目标 owner、source、score/margin、连续性、可选 `execution_grant.authorization_ref`、追问与最终 owner。宿主处理的条目使用 `decision=host` 和 `target=null`，最后一轮由宿主处理时 `final_owner=null`。缺失路由证据时使用 `unavailable|not_applicable`。
- `execution_process.steps/attempts` 分开记录 skill 的 `why/what/how` 与多次尝试。
- `execution_result` 使用结构化 artifact、changed file、validation、risk 和 next step。
- `evidence_quality` 标记证据来源，以及输入与验证证据是否完整。
- `git_evidence` 只保存仓库相对路径、branch、产出 commit、关联 commit 和交付状态；代码事实依赖 Git，不复制代码、diff 或完整命令日志。
- `decision_context` 保存关键决策的理由、未采用方案、约束与契约引用；只写可审计事实，不补造历史思考过程。
- `agent_assessment=success` 默认直接闭环，不进入 pending；用户后续补充问题时更新同一记录，list/review 通过派生的 `effective_outcome` 反映 `partial|failed`，同时保留最初的 Agent 证据判断。用户还可单独反馈 `routing_quality` 和 `expected_skill`。
- 历史回填或已由另一条成功 TaskRecord 明确解决的旧 pending，可通过 `resolve-pending` 关闭为 `user_feedback.status=not_applicable`；原始 Agent 判断保持不变，用户完成度、满意度和路由质量仍为 `unknown`。沉默或超时不是关闭依据。
- `provenance.cwd` 在当前仓库内使用相对路径，在用户目录下使用 `~/...`；只有无法便携表达的外部位置才保留绝对路径。
- `learning_signal.candidate_refs` 可引用当前 learning candidate；`extensions.wb_learning.resolutions[]` 由 `wb-finalize` 按 fingerprint set 语义维护最小 `promoted|rejected` resolution。`wb-learning` 只通过 owner API 请求 link/resolve，不直接改 JSON。

Canonical TaskRecord 使用“一任务一 JSON”，而不是 JSONL：反馈会更新同一记录，单条任务需要独立校验、定位和原子替换。JSONL 只适合追加事件流；本目录不保存 turn/tool/provider 事件流。Schema 位于 `apps/agent/conf/task-record/v2.schema.json`。

Workbench 的 `WB_OWNER_RESULT_V1` closeout adapter 接受可选 `routing_entries`：owner 在只保留可见用户正文的同时，必须把真实收到的路由字段与 `client_request_id` 单独携带。`sn-finalize record-result --file <receipt.json>` 校验 project scope、脱敏、记录 trace，并按实际 request ID 去重；没有收到路由时省略该字段，不从 `execution_process.steps` 猜测。Skill usage 从通过 TaskRecord 校验的当前记录统计，历史别名仅在读取展示时归一化，不回写历史、不将旧名称计为当前路由覆盖。

Learning namespace 命令：

```bash
scripts/agent-run wb-finalize link-learning \
  --task-id <task-id> --candidate-id <candidate-id>
scripts/agent-run wb-finalize resolve-learning \
  --task-id <task-id> \
  --fingerprint sha256:<digest> \
  --candidate-id <candidate-id> \
  --status promoted \
  --target-ref <workspace-relative-path>
scripts/agent-run wb-finalize list-learning-resolutions --json
```

Resolution 不保存 prompt、candidate 正文、diff 或用户身份；完整 resolved fingerprint set 每次从全部 TaskRecord 派生，不另建 cache。

`scripts/agent-run wb-finalize repair` 只预览当前 Schema 与生命周期的确定性修复，`--write` 才在同一锁内逐条原子写回。修复保留原时间戳；无法确认的路由、反馈和验收证据保持 `unavailable|unknown|not_evaluated`。

历史 Codex 补录使用：

```bash
scripts/agent-run wb-finalize backfill-codex --from <YYYY-MM-DD> --to <YYYY-MM-DD>
scripts/agent-run wb-finalize backfill-codex --from <YYYY-MM-DD> --to <YYYY-MM-DD> --write
```

默认命令只做 dry-run，并按 session ID 合并 `~/.codex` 与 `~/.codex-aip`。`--write` 才会把已有 backfill 移到 `observed_at` 对应日期，并从存在且可校验的 AgentRun `result.json` 恢复遗漏任务；源 JSONL 与结果文件始终只读。历史发生时间写 `created_at/finalized_at`，本次补录或迁移时间写 `extensions.historical_backfill.recorded_at/migrated_at`。迁移前的合法 Task ID 保存在 `previous_task_ids` 并可继续用于定位；canonical Task ID 使用历史日期时间与确定性 source fingerprint，重复执行不会重复建档。

`history/tasks/**` 与本文件进入 Git，访问边界等同当前仓库；`history/` 不保存本机 state、lock 或 cache。任务记录不得包含 secret、原始图片、完整 Provider transcript、工具原始日志、代码副本或与当前任务无关的整段对话。跨设备迁移只依赖 TaskRecord 和 Git，不能据此复原完整会话。
