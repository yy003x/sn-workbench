---
design_id: wb-design-sn-cli
design_type: workflow-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-21
---

# wb-design 混合执行工作流契约

> 历史契约：`wb-design` 及其 controller/runtime registry 已退役。本文件仅保留迁移审计，当前 Skill、
> Stage 与 execution extension 事实以 `configs/skills.yaml`、各 Source 的 `stages.yaml` 和
> `documents/designs/contracts/workbench-model-stage-contract.md` 为准。

## 结论

`wb-design` 使用专用 deterministic controller 管理五个阶段：需求定义、架构设计、独立审查、
设计确认与落地步骤、实现后的 contract 收敛。

Codex/Claude 交互线程的所有阶段均走 `host_agent` continuation：每次优先创建全新 subagent，
`review` 必须由注入 `independent_reviewer` role 的独立 subagent 完成，其余阶段仅在启动前确认
宿主无 subagent 能力时可由当前主线程完成。headless 的 `review` 仍通过
`wb-model --stage wb-design.review` 调用隔离的 `sn-cli exec cc`。所有阶段共用 canonical artifact
chain，不依赖 Provider history，也不创建 Runtime Session/Run。

## Workflow

```text
define
→ clarify?
→ ready
→ design
→ review
→ confirm
→ plan
→ planned
→ execute?
→ align?
→ update
→ done | blocked
```

- `define`：读取用户 request、当前上下文、规则、现行 contract 和 `wb-repo` evidence。
- `clarify`：只保留会改变功能、范围、风险、owner、数据边界或验收的当前主问题批次。
- `ready`：目标、范围、关键事实、约束、验收和授权边界足以支撑设计。
- `design → review`：host 原位修改当前 pending，随后 `cc` 只读审查；`revise` 最多循环 3 轮。
- `confirm`：设计已写入 canonical pending，等待用户确认。
- `plan → planned`：设计已确认，正在生成或已经生成落地步骤；不代表已授权实施。
- `execute`：pending 为 `design_state=active`，已交给 `wb-work`。
- `align`：已取得实际 diff 与确定性验证证据，正在收敛 current contract。
- `update`：已给出 contract 收敛建议，等待原位应用和 readback/promotion。
- `done | blocked`：terminal 状态；journal 收口并清理 active run。

## Clarify 与有界追问

clarify 必须闭合 problem、target outcome、scope、non-goals、current facts、constraints、
validation 和 authorization，并输出非空 `definition.goals`、`definition.non_goals` 与
`definition.acceptance`，明确“做什么、不做什么、如何验收”。能由当前对话或事实 owner
取得的信息不得询问用户。

主问题每批 1–3 个，默认最多 3 批，loader 允许显式调整到最多 6 批。partial answer 只关闭
对应问题；相同 idempotency key 的回答重放不增加 revision 或 artifact；side question 不创建
新 batch、不消耗次数，也不替换当前未回答问题。

仓库 evidence 固定为 1 次 initial 加最多 2 次 supplement。额度用尽仍缺关键事实时，workflow
进入 `blocked`，不调用 design，也不用假设补齐。

## Stage 执行映射

| Stage | 交互式 host delegation | headless executor | 输出语义 |
| --- | --- | --- | --- |
| `wb-design.clarify` | `subagent_preferred` | `host_agent` | 阶段一需求定义与准备度 |
| `wb-design.design` | `subagent_preferred` | `host_agent` | 阶段二完整设计正文，后续轮次为原位替换正文 |
| `wb-design.review` | `subagent_required / independent_reviewer` | `sn_cli/profile/cc` | 阶段三结构化 `accept | revise | blocked` 审查 |
| `wb-design.plan` | `subagent_preferred` | `host_agent` | 阶段四已确认设计的落地步骤 |
| `wb-design.align` | `subagent_preferred` | `host_agent` | 阶段五 diff/tests 与 current contract 收敛建议 |

交互式 stage submission 仍记录 `executor=host_agent`，subagent 是一次性 host orchestration 细节。
`configs/skills-execution.yaml` 只作为 headless 的 sn_cli Stage 登记与 profile 事实源；review 不得配置
fallback 或 failure recovery。`apps/agent/conf/skill-runtime.yaml` 只为 headless review 声明固定
watchdog 和禁用恢复。

## Host Stage 协议

controller 不伪装成能够启动当前 `host_agent`。host Stage 采用两段式调用：

1. controller 校验 phase/revision、回读全部输入 artifact，返回
   `status=host_agent_required`、闭合 `host_task.prompt` 与 `content_digest`；
2. 当前 host 为该 Stage 创建全新 subagent；review 注入 `independent_reviewer` role 且不允许主线程
   fallback，其它 Stage 只在启动前确认能力不可用时可由主线程生成单个严格 JSON object；
3. 调用方把 JSON result file、实际 executor 与原 `content_digest` 回填同一命令；
4. controller 用当前 artifact context 重建 prompt，只有 revision、digest 和输出 schema 均匹配时
   才持久化完成摘要。

host task 只有 `side_effects=read_only`，且明确 `fresh_context=true`、`reuse=false`、启动后失败不得
改由主线程重复语义调用。prompt 通过 stdout 交给 host，不写入 active run；result 只以结构化
业务 artifact 保存。context 改变、executor 不合规或 digest 不一致时 fail closed，不接收旧结果。

## Review executor 协议

交互式 review 由 host 的全新原生 subagent 执行，不读取默认 `skills-execution.yaml`，也不探测或
调用 `sn-cli`；subagent 不可用时 fail closed，不允许设计主线程自审。显式 `--config` 或
`WB_SKILL_EXECUTION_CONFIG` 仍必须存在且可完整解析。

headless controller 只为 review 调用 `.bin/agent_python wb-model --stage wb-design.review`（实现位于
`apps/agent/model_dispatch.py`）；`wb-model` 根据 profile 类型形成 `sn-cli exec cc`，prompt 通过
stdin 传递。controller 在 subprocess 前调用 live `sn-cli --json profile show cc`，并要求 profile
为 `kind=cli`、effective command basename 为 `claude`、不声明固定 argv，且
`CLAUDE_CONFIG_DIR` 使用预期 `${HOME}/.claude-aip` 模板。

执行时 controller 创建临时 HOME 与只包含 `dontAsk`/read-only allowlist 的 Claude settings，启用 safe mode，
并用 macOS `sandbox-exec` 在 OS 层拒绝仓库和其它路径写入，只允许临时 HOME 与 sn-cli 本地诊断
日志写入；Provider 网络保持可用。任一事实或系统隔离能力无法证明时不启动模型。输出只有通过
UTF-8、JSON、Stage schema 和 artifact 上限校验后才写 workflow state。失败不消费 review round，
保持当前 pending 可显式重试，不允许跳过 review。

## 三轮原位审查

每轮 `design` 由 host 返回完整替换正文，controller 通过 `DesignStore.publish_pending` 或
`replace_pending(expected_etag)` 原位维护同一 `pending/<slug>.md`，然后执行一个 review：

- `accept`：review 状态为 `passed`，进入 `confirm`；
- `revise` 且 round `< 3`：状态为 `revise`，findings 进入下一轮 design 输入；
- 第 3 轮仍为 `revise`：状态为 `review_exhausted`，保留未解决 findings；继续确认必须独立记录 `proceed_with_findings`，不伪装为通过；
- `blocked`：表示缺少权威事实或用户决策，terminal blocked，不参与自动通过。

三轮上限只收敛设计质量流程，不授予设计确认、implementation、Git、远端写入或 risk grant。

## Canonical artifact chain

```text
clarify <- request + context + wb-repo evidence + confirmed answers + prior clarify
design round 1 <- requirements definition + 上述全部输入
review round N <- current design + requirements/evidence
design round N+1 <- current design + review findings + requirements/evidence
plan <- review passed + confirmed pending + design confirmation + 上述全部输入
align <- pending design + implementation plan + actual diff/tests evidence + 上述全部输入
```

每个 artifact ref 包含 `id`、`kind`、run-relative `relative_path`、raw bytes `sha256` 和
`bytes`。Stage 前重算并 readback；缺文件、路径越界或 digest/bytes 不一致时 fail closed。
active run 只保存 artifact、结构化 Stage 结果及 executor/transport/profile/effort/content digest
完成摘要，不保存拼接 prompt、Provider transcript、stdout 或 stderr。

## 设计确认、风险授权与实施交接

- 写 pending 需要显式 `write_pending` 授权；首次状态为 `design_state=draft`。
- 设计确认要求 review 为 `passed`，或 `review_exhausted` 已记录 `proceed_with_findings`，并具备用户显式确认和当前 `aggregate_etag`；
  implementation 与 auto handoff 可在后续单独授权。
- 设计确认后总是生成 implementation plan 并进入 `planned`；计划本身不要求也不产生
  implementation 授权。
- 只有已确认 pending、ready plan 和显式 implementation 授权同时满足时才开始实施。
- 准备阶段记录 scope-bound `risk_grant`；出现新的高风险范围、范围变化或方案分叉时停止。
- `auto_handoff` 只决定是否连续交给 `wb-work`，不扩大文件、Git、远端、删除、发布或权限范围。
- `wb-work` 返回实际 task-owned 文件、diff 与验证证据后才进入 align；确定性验证必须为
  `passed`。alignment 完成后先进入 `update`，由独立 `apply-align`
  应用当前正文并通过 CAS/readback 后才晋升 contract。

review 的通过状态和 alignment recommendation 都不产生 implementation、auto handoff
或其它副作用授权。

## DesignStore

设计持久状态只有四种：

| `design_state` | 目录 | 含义 |
| --- | --- | --- |
| `draft` | `pending/` | 已写入，等待确认 |
| `approved` | `pending/` | 已确认，可生成 handoff |
| `active` | `pending/` | 正在实施 |
| `done` | `contracts/` | 已核验的 current contract |

`DesignStore` 在 `DesignIdentity(scope, project_id, design_id)` lock 下提供
`publish_pending`、`replace_pending`、`confirm`、`start_implementation` 和
`promote_aligned`。mutation 必须匹配 expected `aggregate_etag`，采用 atomic write 与
readback；公开 CLI 只保留只读 `plan-path`、`doctor`、`list`，设计写入和状态迁移只经过
controller 与内部 `DesignStore`。

## 运行态与清理

```text
runs/global/wb-design/active/<run-id>/
├── meta.json
├── events.jsonl
├── workflow-state.json
└── artifacts/

runs/global/wb-design/state/cleanup-repair/<run-id>.json
```

workflow state schema version 为 3，使用 revision CAS、per-run file lock 和 durable atomic
write。terminal finish 后 active tree 必须消失；若精确 run tree 仍存在，controller 写专用
degraded marker，同一 DesignIdentity 在 repair 前不能新建 workflow。

`repair --run-id` 默认只 preview。`--write` 校验 marker、skill、run ID、identity、canonical
path 与 residual state digest，只删除该精确 active run，不扫描 sibling。

## 当前事实源

- `configs/wb-design.yaml`：澄清批次、仓库补证、最多三轮 review、profile watchdog、
  prompt/artifact cap 和 cleanup marker root。
- `configs/skills-execution.yaml`：headless sn_cli Stage 登记表；review 的 `profile=cc`。
- `apps/agent/conf/skill-runtime.yaml`：review 的 timeout 与禁用 recovery。
- `apps/agent/conf/schemas/wb-design-workflow.schema.json`：active state、artifact、执行摘要和
  authorization 协议。
- `apps/agent/design_controller.py`：唯一 workflow 写入口、host result 校验与 headless profile 安全门禁。
- `apps/agent/design_manager.py#DesignStore`：设计文档 CAS 与状态转换。

## 验证

```bash
.bin/agent_python -m unittest \
  apps.agent.tests.test_design_controller \
  apps.agent.tests.test_design_manager_status \
  apps.agent.tests.test_skill_execution \
  apps.agent.tests.test_wb_model_dispatch
.bin/agent_python wb-design doctor --json
.bin/agent_python -m apps.agent.skill_execution validate
.bin/agent_python -m apps.agent.skill_index --check
.bin/agent_python -m apps.agent.skill_doctor lint
.bin/agent_python -m apps.workspace.cli.validate_root_layout
WB_MODEL_CALLER=headless sn-cli --json profile show cc
```

交互式五个 Stage 都返回 `host_agent` task，其中 review 为 `subagent_required`，其余为
`subagent_preferred`；默认配置和 `sn-cli` 缺失不影响该路径。headless 五个 Stage 的 resolve 结果
依次为 `host_agent, host_agent, sn_cli/profile/cc, host_agent, host_agent`。review 的 fallback 与
failure recovery 必须为空；headless live profile、隔离 HOME、`dontAsk` 只读 allowlist 和
`sandbox-exec` 写入拒绝必须通过 controller 检查。
