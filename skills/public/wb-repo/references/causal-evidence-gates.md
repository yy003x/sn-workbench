# Causal Evidence Gates

`diagnose` 的目标不是复述 symptom，而是在同一仓库快照内区分竞争假设并给出可复核的因果结论。

## 调查顺序

1. 固定 target root、HEAD、branch 和工作树摘要；后续证据必须属于该快照。
2. 写出至少两个能解释 symptom 的假设；若不存在合理替代项，明确排除依据。
3. 为每个假设寻找支持证据和反证，优先读取真实入口、loader、live config、schema 与执行结果。
4. 只有一个假设同时解释触发条件、执行路径和观测结果时，才收敛 root cause。
5. 给出 owner 可执行的最小验证，但 `wb-repo` 自身保持只读。

## 结论门禁

- `root_cause=null` 时 `causal_chain=[]`；证据不足不得用措辞强度替代证据。
- 非空 `root_cause` 必须有非空 `causal_chain`，并由至少一个带直接 `evidence` 的
  `confirmed|likely` finding 支撑。
- `possible` finding、模型常识、README 声明或跨快照材料只能形成假设，不能单独证明根因。
- `counter_evidence` 必须真实记录；它足以推翻结论时应降低状态或保留 open question。
- evidence 使用当前 target root 内真实存在的 repo-relative path；旧 checkout、其它分支或外部日志
  只有在明确绑定当前快照后才能升级为直接证据。

## 完成信号

结果通过 `InvestigationResult/v1` 校验，root cause 与 causal chain 一致，确定性 finding 的证据路径可
回读，并清楚区分已证明事实、最可能解释和仍待确认项。
