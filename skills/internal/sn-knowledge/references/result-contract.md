# Knowledge Result Contract

`wb-knowledge-result/v1` 是任意宿主都可生成和验证的稳定结果。schema 约束字段和类型，Skill-local
validator 额外检查 identity、provenance、路径、写入 readback 与完成语义。

## 结果结构

- `sources`：本次实际读取并完成 hash 的 SourceIdentity。
- `items`：single/batch 中的逐 source 状态与产物；失败项必须有 error。
- `matches`：检索或读取命中；success 结果中的事实命中必须标记 source readback。
- `fusion_records`：融合陈述、参与 source、具体 provenance 和冲突状态。
- `writes`：相对 target root 的实际动作、结果 hash 与 readback。
- `validation`：确定性校验名称、状态和证据。
- `receipt`：输入摘要、实际 actions、最后已验证 checkpoints 与 incomplete。
- `unresolved`：partial/blocked/failed 的剩余问题。

## 跨字段规则

- `single` 恰好一个 source；`batch` 至少一个；`fusion` 至少两个且必须有 fusion record。
- item、match 和 fusion 引用的 source id 必须存在；source id 不能重复。
- fusion provenance 不能为空，冲突只能显式标记 `aligned|conflicting|unknown`。
- 写操作 success 必须有显式 target root、至少一个 write、成功 readback 和通过的 validation。
- artifact/write path 必须是安全相对路径，不接受绝对路径、反斜杠或 `..`。
- `success` 的 receipt 不能有 incomplete；`partial|blocked|failed` 必须说明 unresolved。
- validation failure 与 partial side effect 不能被总状态标成 success。

## 最小 receipt

`input_digest` 固定 request 的业务字段；`actions` 记录实际执行而不是计划动作；`checkpoints` 只记录已
通过 readback 的状态。恢复时先比对 input digest、source hashes 与 target readback，再从第一个缺失
动作继续。receipt 不保存 secret、凭据、原始对话或不必要的全文副本。
