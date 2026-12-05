---
design_id: workbench-model-stage-contract
design_type: model-stage-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-create-skill
manager: wb-create-skill
last_updated: 2026-09-02
---

# Workbench Model Stage 契约

## 结论

Stage 是业务 Skill 拥有的稳定任务单元，执行扩展不是 Stage owner：

```text
Skill Source
  -> business Stage contract
  -> optional execution metadata
  -> Main Agent | wb-subagent | wb-model | durable workflow
```

`Stage != Agent`、`Stage != Prompt`、`Stage != Model`、`Stage != Execution Location`。更换 model、
profile、reasoning effort、fresh context 或 subagent 拓扑不产生新 Stage。

## 唯一事实源

业务 Stage 的 `stages.yaml` 与 prompt/schema/reference/validator 位于所属 Skill 的唯一 Source：

- Public：`public/<skill>/`；
- Workbench：`workbench/<skill>/`；
- Project：`skills/<project>/<skill>/`。

Stage schema 为 `portable-skill-stages/v1`。每个 Stage 描述：

- `description`：业务目标；
- `effects`：不可被执行优化放宽的副作用边界；
- `delegation`：领域 role 与可选 instructions；
- `execution_hints`：可忽略的 context/isolation/quality/parallelizable/durability 建议；
- `execution_requirements`：不能 fallback 的硬能力要求；
- `completion` 与 `retry`：业务完成和重试边界。

Stage 禁止声明 executor、transport、provider、model、profile、native tool 或
`reasoning_effort`。`source.skill/source.stage` 只作 identity、日志、receipt、metrics 与可选部署
override key，不得用于业务 policy lookup。

## 执行扩展

`wb-subagent` 是可选 native-agent extension。它消费 self-contained `SubagentRequest/v2`，只根据
request 的 delegation/execution metadata/effects 与 `public/wb-subagent/config/hosts.yaml`
解析当前 Host 的 launch plan；它不维护 Stage registry。

`wb-model` 是可选 headless extension。它消费 self-contained `ModelExecutionRequest/v1`，从
`public/wb-model/config/profiles.yaml` 解析 generic quality profile；
`config/overrides.yaml` 仅提供可删除的部署优化。Override 不得改变 prompt、objective、effects、
completion 或 authorization。

durable task 由 Session/Workflow owner 管理，不得伪装成 ephemeral extension。删除 `wb-subagent`、
`wb-model`、其 overrides 或 `sn-cli` 后，除声明硬 `execution_requirements` 的 Stage 外，Host 应直接
执行同一业务 contract。

## 调用链

```text
owner Skill
  -> render self-contained request + content digest
  -> validate business effects and execution requirements
  -> choose available execution path
  -> execute once
  -> owner validates output and completion
  -> owner applies authorized effects/readback
```

执行扩展输出只是 execution result；业务 owner 始终持有 validator、写入、readback 与最终完成判断。
启动失败不得隐式重复可能有副作用的业务动作。

## Scope 边界

本契约不改变 Skill 的结构 Scope 规则。Public Skill 必须自包含，不能依赖 Workbench execution
extension；它只能提供 optional hints。Workbench/Project 可以选择使用 extension，但依赖声明仍须满足
`Public <- Workbench <- Project` 的 outward-only 规则。

结构 Scope、Source、dependency 与 Host Projection 的唯一契约见
`documents/designs/contracts/workbench-skill-scope-projection-contract.md`。

## 验证

```bash
.bin/agent_python -m apps.agent.portable_stages validate
.bin/agent_python -m apps.agent.skill_execution validate
.bin/agent_python skill-governance validate --json
```

通过标准：业务 Stage 无执行层字段；请求 self-contained 且 digest-bound；extension 不查询中央 Stage
registry；owner validation 仍为完成信号。
