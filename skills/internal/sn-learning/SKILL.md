---
name: sn-learning
description: "Turn bounded, redacted outcome evidence into portable LearningCandidate/v2 records. Use for repeated patterns or explicit durable-learning requests; do not read raw transcripts, authorize changes, train candidates, or mutate target assets."
metadata:
  short-description: "历史证据提炼与学习候选生成"
  category: workbench
---

# sn-learning

`sn-learning` 是 evidence-to-candidate owner。它从调用方提供的有界、脱敏且可定位证据中识别重复摩擦、
稳定方法、路由问题和明确学习意图，经过确定性 gate 后生成 `LearningCandidate/v2`。它不批准、训练或
执行候选，也不修改 memory、rule、Skill、代码、配置或知识库。

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-learning.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 输入边界

- Canonical 自动学习证据：已经收口的 TaskRecord/TaskOutcome 或脱敏 `SessionDigest/v1` logical refs、
  fingerprint、independence key、currentness、maturity、claim 和可用的 validation ref。
- 明确用户学习要求：只作为 `user_statement + user_confirmed` evidence，不从沉默或模型推断产生。
- 可选的 review window、budget、target registry 和既有 candidate revision。
- `SessionDigest/v1` 可作为 `session_digest + corroborated` evidence；必须保留 source digest 与独立 Session
  identity，且不能以摘要冒充 `validated`。raw Session、Provider transcript、完整消息和工具日志不得输入
  candidate。

宿主 TaskRecord、scheduler、数据目录和 manager 均是可选 adapter。Portable Source 不依赖固定仓库、cwd、
用户名或运行时。

## 输出

- Gate 未通过：`LearningReview`，说明不足项，`candidate_created=false`。
- Gate 通过：满足
  [`schemas/learning-candidate.schema.json`](schemas/learning-candidate.schema.json) 的
  `LearningCandidate/v2`。
- Candidate 只表达为什么需要改、希望改成什么、作用边界和验收案例；不包含 authorization、preview、
  owner receipt、promotion 或 readback。

候选合并键为 `topic_key + semantic_class + scope + target.type`。新增独立 evidence 时递增 revision 并重算
`candidate_digest`；同一 revision 的 canonical digest 必须稳定。

## 确定性 gate

- `repeated_friction`、`stable_method`、`routing_mismatch`：至少 2 个独立、current、
  `corroborated|validated` evidence。
- `validated_success`：至少 2 个独立、current、`validated` evidence。
- `stable_preference`、`explicit_request`：至少 1 个 current、`user_confirmed` 用户陈述。
- 多 signal candidate 必须逐项通过，不能相互替代。
- knowledge candidate 必须为单 project scope；无来源的经验摘要不得伪装成领域知识。

## 流程

周期性用量复核与证据适配边界见 [usage-review-loop](references/usage-review-loop.md)。

`collect -> normalize -> gate -> synthesize -> validate -> upsert -> handoff`

1. **Collect**：只读已允许证据的 metadata、claim 和 stable refs。
2. **Normalize**：脱敏、去重 fingerprint，保留 independence key 和 currentness。
3. **Gate**：本地确定性计算；不足时停止，不创建弱 candidate。
4. **Synthesize**：模型只可补充 problem、desired behavior、change outline、constraints、exclusions 和
   acceptance cases，不得改 evidence、scope、target 或 gate。
5. **Validate/upsert**：validator fail closed；原子写入调用方显式 candidate store。
6. **Handoff**：状态止于 `ready_for_training`，后续交给 `sn-training`。

`review_synthesis` 的模型边界仍由 [`stages.yaml`](stages.yaml) 定义；确定性收集、gate、schema、digest、
upsert 和 readback 不是模型 Stage。

## 状态与恢复

- `ready_for_training`：通过 gate，尚未进入 TrainingRun。
- `in_training`：由 candidate store 在绑定精确 TrainingRun 后更新。
- `resolved`：仅接受带 finalize readback 的 `TrainingResolution`。
- `superseded|blocked`：保留原因和 lineage，不声称目标已改变。

Candidate 写入失败不得先写 TaskRecord link；TaskRecord link 失败时回滚新 candidate。关闭 active candidate
前必须先回读 resolution。外部状态 unknown 时保留 candidate，从最后一个已验证 checkpoint 恢复。

## 安全边界

- 不从一次普通事件推断稳定规则；显式用户学习意图除外。
- 不复制原始输入、完整会话、日志正文、secret、个人身份、代码或 diff。
- Candidate 不携带写授权，Skill 路由、scheduler 或模型置信度也不产生授权。
- `sn-learning` 不调用 target owner，不写长期资产，不实现另一个 owner 的目标。

## 验证

```bash
.bin/agent_python -m skills.internal.sn-learning.scripts.validate_candidate --input <learning-candidate.json> --json
python3 -m py_compile scripts/validate_candidate.py
PYTHONPATH='' python3 -m unittest discover -s tests -p 'test_*.py'
```

## 完成信号

- 每个 signal 的独立性、currentness 和 maturity 通过确定性 gate。
- scope、semantic class、target、边界及 positive/boundary/regression 验收案例完整。
- `candidate_digest` 与 canonical candidate 内容一致。
- 输出状态为 `ready_for_training`，且不存在授权、promotion、target mutation 或 raw transcript。
