---
name: sn-model
description: "Optionally execute a self-contained portable request through a local sn-cli headless profile. Resolves only generic quality and bounded deployment overrides; business semantics and completion stay with the caller."
metadata:
  short-description: "可选的通用 headless 模型执行适配器"
  category: workbench
---

# sn-model Skill

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-model.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 概览

`sn-model` 是可选的 headless 模型适配器。它消费完整 `ModelExecutionRequest/v1`，把抽象
`quality=economy|balanced|strong` 映射为本目录的部署 profile，按实际 profile kind 构造 `sn-cli exec|req <profile>`，并可执行
一次 ephemeral 调用。

它只拥有分发/诊断 Stage，不拥有调用方业务 Stage、prompt、授权、写入、validator、路由或长期 Session。业务 Skill 即使没有
`sn-model` 或 `sn-cli` 也必须保持完整：`isolation=preferred` 时调用方可在当前 Host 直接执行；
`execution_requirements.isolation=required` 或 durable requirement 则明确 unavailable。

## 可选外部能力

`sn-cli` 是显式可选外部 CLI。计划阶段先探测可执行文件；找不到时返回
`status=unavailable, reason=sn_cli_unavailable`，不尝试读取 Runtime 私有目录，也不假装执行成功。

本目录 `config/profiles.yaml` 只是可替换的部署默认值；实际 profile 是否存在必须由安装版本的
`sn-cli profile show/check` 判断。`config/overrides.yaml` 只能按 `source.skill/source.stage` 覆盖部署参数，
删除 override 后回到通用 quality mapping，不改变业务请求。

## 输入契约

Host helper 使用唯一 `.bin/agent_python sn-model` 命令 id。执行回执符合
`schemas/model-execution-receipt.schema.json`，由 dispatcher 写到 Host 指定的新文件；正文只属于业务结果。
owner 校验后再落盘：health 保留 executor/runner/profile/digest，learning 回传 execution_receipts，
training 保存 model-execution-receipts.json，Lark adapter 回传 execution_receipt。不得从模型正文认领这些字段。

请求符合 `schemas/model-execution-request.schema.json`：

```json
{
  "schema_version": "ModelExecutionRequest/v1",
  "source": {"skill": "example-skill", "stage": "synthesize"},
  "prompt": "完整且可独立执行的业务任务",
  "content_digest": "sha256:...",
  "delegation": {"role": "evidence_synthesizer"},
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

`content_digest` 绑定 prompt、delegation、hints、requirements、effects 和 completion；`source` 与
`instance_id` 只用于标签和可选部署 override，不进入语义 digest，也不能改变授权或业务 policy。

## 解析与执行

```text
validate request and digest
  -> validate local deployment policy
  -> resolve generic quality
  -> apply optional deployment-only override
  -> check requirements/effects and sn-cli capability
  -> render plan or run one sn-cli exec call
  -> return raw result to the business owner
```

入口完全位于 Skill 内：

```bash
.bin/agent_python -m skills.internal.sn-model.scripts.resolve validate-config
.bin/agent_python -m skills.internal.sn-model.scripts.resolve plan --request-file <request.json>
.bin/agent_python sn-model --request-file <request.json> --receipt-file <new-receipt.json>

# 显式部署诊断；不修改业务请求
.bin/agent_python -m skills.internal.sn-model.scripts.resolve plan --request-file <request.json> \
  --sn-cli /path/to/sn-cli --profile <profile_id> --effort <effort>
```

`plan` 不调用模型，输出 profile、command、stdin delivery、timeout、override 命中和 unavailable 原因。
实际执行只通过 `sn-model` 命令 id；source-local resolver 不提供第二个 run 入口。精确执行 argv 用
`sn-model --request-file <request.json> --print-command` 按已安装 profile kind 回读；不会启动模型。

## 部署 override 边界

允许覆盖：`profile`、`effort`、`fallback_profile`、`live_progress`、`timeout_seconds`、
`recover_on_failure`。这些字段只描述执行环境，不能修改 prompt、effects、completion、授权、目标或结果格式。

当前适配器不会在一次调用失败后隐式重放同一语义任务；配置中的 fallback/recovery 字段只作为兼容的
部署元数据保留。需要重试时由业务 owner 根据幂等性和失败证据作新决定。

## 安全边界

- 支持 `effects=readonly|local_write|repo_write`；effects 只是声明，不构成授权。
- remote/irreversible effects、required isolation 和 durable execution 返回 unavailable。
- 不接受业务请求直接指定 provider/model；CLI 参数只用于明确的部署诊断。
- 不创建 Session/Run，不读取或编辑 Runtime 私有存储，不保存 transcript 或业务结果。
- Provider 输出只是 execution result；调用 owner 必须做 schema、validator、readback 和完成判断。

## 输出与失败

- `plan`：`ModelExecutionPlan/v1` JSON；ready 才能执行。
- 命令 id：成功时输出规范化的模型正文及独立 receipt；失败只输出脱敏诊断，退出码为 2 或可恢复错误码 75，不重跑。
- 请求、digest、policy、capability 不合法返回 2；timeout 返回 75。
- adapter 不可用时本次无头调用阻断，不自动切回 Host/subagent；交互调用的 execution_required 由真实存在的 Host 承接。

## 验证

```bash
.bin/agent_python -m skills.internal.sn-model.scripts.resolve validate-config
python3 -m unittest discover -s tests -p 'test_*.py'
```

## 完成标准

- request 与语义 digest 通过校验；
- 报告 generic quality、override 命中、实际 profile 和命令能力；
- required requirement 不被 fallback 降级；
- 调用 owner 对业务结果完成最终校验。
