---
name: sn-training
description: "Refine LearningCandidate/v2 records, validate them before and after a change, coordinate the exact target owner, and persist an auditable resolution. Not model-weight training."
metadata:
  short-description: "学习提炼、目标改进与审计闭环"
  category: workbench
---

# sn-training

`sn-training` 是学习闭环的控制 owner。它不生成 Candidate，也不直接夺取目标数据的所有权；它冻结
`sn-learning` 产生的 `LearningCandidate/v2`，执行正向、边界和回归用例，形成确定的变更计划，委托
`sn-memory`、`sn-rules`、`sn-create-skill`、`wb-work` 或 `sn-knowledge` 完成目标修改，并在回读后写入
`TrainingResolution/v1`。

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-training.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 两类职责

1. 提炼与验证：校验 Candidate 的 revision/digest、证据成熟度、scope、目标 owner 和三类验收用例；
   所有 verdict 必须来自实际 validator、命令结果或 owner receipt，不能用字段存在代替执行。
2. 自身改进落地：针对历史使用记录与结果，生成 `TargetChangePlan/v1`，按目标委托唯一 owner，执行
   post-change 回归，验证目标 hash/readback，解析 Candidate，并保存完整执行记录。

## Owner 路由

- memory → `sn-memory`
- rule → `sn-rules`
- skill → `sn-create-skill`（模板能力先由 `sn-learning` 归一化为 skill）
- code/config → `wb-work`（脚本能力先由 `sn-learning` 归一化为 code）
- knowledge → `sn-knowledge`

`sn-training` 只协调、冻结、验证和结案。实际规则、记忆、Skill、代码、配置与知识写入仍由上面的
owner contract 完成；owner receipt 缺失、目标越界、revision 漂移或回归失败都必须阻断解析。

## 契约与完成信号

- `TrainingRequest/v2`：一个 pre/post 阶段及其实际观察证据；
- `TrainingEvaluation/v2`：确定性 verdict；
- `TargetChangePlan/v1`：精确 owner、targets、operations、validation cases 和 recovery；
- `TargetExecutionReceipt/v1`：目标前后 hash、changed/readback 与 owner 结果；
- `TrainingResolution/v1`：最终 `resolved|planned|blocked|failed` 记录。

计划的 `validation_cases` 只引用 Host 注册并根据精确 targets 选择的 `check_id`，不接收模型生成的
shell/argv。Host 在写入前冻结实际命令，写后必须执行完整必要检查集；模型不能通过只选择轻量检查
绕过回归。旧的 `command` 字段应重新规划为 `check_id`，不得直接执行历史 argv。

实际写入必须匹配有效的上游授权；Workbench 的 `run` 还要求 `--allow-write`，adapter 将完整 preview
绑定为一次性 grant，在 owner 首个副作用前 claim，并在真实回读后记录 receipt。缺少授权、目标漂移或
owner transport 不可用时失败。Agent owner 通过 Host transport 执行自己的 contract；manager 使用
canonical API；不允许用通用文本写入冒充 Skill、知识或实现 owner。

失败 Candidate 可以从 `blocked` 开始新 attempt，每次 attempt 使用独立 run id，保留旧 receipt。
`in_training` 不自动重放：先由对应 owner 回读、恢复或结算已有 attempt。部分写入或 timeout 不触发
控制器盲目恢复文件；已有脏目标继续阻断，owner 恢复完成后才能重新执行。单证据用户确认候选同样
执行三类验证；边界负例必须真正破坏输入，不能把合法单证据截断成自身。
Workbench 的 model transport 同时禁用 fallback 与 failure-recovery 重放，不能仅靠部署默认值保障
写任务只执行一次；超时后的不确定结果必须先由 owner 回读。

只有 pre evaluation=pass、owner receipt=success、所有目标 readback=true、post evaluation=pass，且
Candidate revision/digest 仍匹配时，才可将 Candidate 置为 `resolved`。`planned` 和 `blocked` 不是成功。

## Portable evaluator

```bash
.bin/agent_python -m skills.internal.sn-training.scripts.evaluate --input request.json --json
.bin/agent_python -m skills.internal.sn-training.scripts.evaluate --input request.json --output evaluation.json --json
```

evaluator 只判定已经观察到的案例，不修改任何目标；Workbench adapter 负责实际执行、owner handoff、
持久化、恢复和 readback。

## 验证

```bash
python3 -m py_compile scripts/evaluate.py
PYTHONPATH='' python3 -m unittest discover -s tests -p 'test_*.py'
```
