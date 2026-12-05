---
name: sn-subagent
description: "Optionally adapt self-contained portable execution requests to native host subagents using capability and quality policy only. Returns an explicit fallback or unavailable result when the host has no native subagent surface."
metadata:
  short-description: "将可移植请求适配为原生 subagent 启动计划"
  category: workbench
---

# sn-subagent Skill

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-subagent.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 概览

`sn-subagent` 是可选的 Generic Native Subagent Execution Extension。它只消费业务 owner 已经闭合的
`SubagentRequest/v2`，根据 `execution_hints.quality` 和当前宿主能力返回
`SubagentLaunchPlan/v2`。它没有业务 Stage registry，也不按 `source.skill/source.stage` 查询策略。

Public Skill 不依赖本 extension：`execution_hints.isolation=preferred` 且 extension 不存在时，当前
Agent 可以直接执行同一业务 contract；只有 `execution_requirements.isolation=required` 才必须由宿主
提供真正隔离能力。extension 不生成授权，也不能改变 `effects`、`completion` 或业务目标。

## 输入与输出

请求必须自包含：

```json
{
  "schema_version": "SubagentRequest/v2",
  "source": {"skill": "wb-repo", "stage": "investigate"},
  "prompt": "完整业务任务",
  "content_digest": "sha256:...",
  "delegation": {"role": "repository_investigator"},
  "execution_hints": {
    "context": "fresh",
    "isolation": "preferred",
    "quality": "strong",
    "parallelizable": false,
    "durability": "ephemeral"
  },
  "effects": {"class": "readonly"},
  "completion": {"owner_validation": "required"}
}
```

`source` 只进入日志标签、plan 和 receipt。`content_digest` 绑定 prompt、delegation、hints、requirements、
effects 和 completion，不绑定 source identity。输出只包含宿主原生工具、参数、质量解析、digest 和
启动前 fallback；业务结果继续交回调用 owner 校验。

## Workflow

`validate request → verify digest → validate effects/requirements → detect host → resolve quality → build native plan → host launch → receipt`

- `config/hosts.yaml` 只保存宿主检测、工具偏好、支持的 effects 和 quality mapping。
- 宿主模型名和 `reasoning_effort` 只能出现在本 extension 配置和启动计划中。
- Codex 与 Claude 可解析原生工具；Grok 当前没有已知原生 subagent 工具，必须显式返回
  `fallback` 或 `unavailable`，不得伪造工具调用。
- 配置模型在启动前不可用时可以继承当前宿主模型；实例已经启动后不得在主线程重复同一语义调用。
- durable requirement、远端写入或 irreversible effects 当前不受支持并 fail closed。

## 命令

```bash
.bin/agent_python -m skills.internal.sn-subagent.scripts.resolve validate-config
.bin/agent_python -m skills.internal.sn-subagent.scripts.resolve plan \
  --available-tool collaboration.spawn_agent \
  --request-file <request.json>
.bin/agent_python -m skills.internal.sn-subagent.scripts.resolve plan --host grok --request-file <request.json>
.bin/agent_python -m skills.internal.sn-subagent.scripts.resolve receipt \
  --plan-file <plan.json> --status launched --executor subagent
```

协议细节见 [references/contract.md](references/contract.md)。

## 引用路由

- self-contained request、source-blind、fallback 与 receipt：`references/contract.md`。
- 宿主工具和抽象质量映射：`config/hosts.yaml`。
- request machine schema：`schemas/delegation-request.schema.json`。

## 安全边界

- 只读解析 request 与本目录配置；不启动进程、不写业务文件、不调用远端系统。
- `effects` 是声明，不是授权；实际 launch 仍必须处于调用方已有授权域。
- `source` 不能影响 quality、model、tool、effects 或 completion policy。
- 不保存 Provider transcript、业务结果、secret 或长期 session state。

## 脚本依赖

- Skill-local：`scripts/resolve.py`、`config/hosts.yaml` 和 request schema。
- Root shared：无；复制本目录后仍可解析请求。
- External/env：Python 3.10+；真正的 native tool 由当前 Agent Host 提供。

## 验证

```bash
.bin/agent_python -m skills.internal.sn-subagent.scripts.resolve validate-config
python3 -m unittest discover -s tests -p 'test_*.py'
```

## 完成标准

- request 和全语义 digest 通过验证；
- source identity 变化不改变执行策略；
- 当前宿主唯一识别；有原生能力时返回 launch plan，无原生能力时明确返回主 Agent fallback
  或 required isolation unavailable；
- owner 继续独占业务结果校验、正式副作用和收口。
