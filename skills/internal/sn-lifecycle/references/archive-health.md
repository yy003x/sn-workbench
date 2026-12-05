# Archive Health and Recovery

Archive health 来自实际文件和 receipt 的确定性对账，不来自文件名、创建时间或模型判断。

## 状态判定

| State | Evidence | Allowed next actions |
| --- | --- | --- |
| `unverified` | 发现 archive，但检查未完成 | doctor、checksum、restore-test |
| `healthy` | manifest、payload、成员集、size、hash 全匹配 | restore、reconcile；满足额外门禁后 cleanup |
| `degraded` | 内容 checksum 可验证，但非内容 metadata/readback 不完整 | reconcile、metadata repair、restore-test |
| `corrupt` | 任一内容 checksum、成员集或 restore digest 不匹配 | 隔离、从 source 重建；禁止 restore/cleanup |
| `missing` | manifest 或 payload 不存在 | 从 source/副本恢复；禁止 restore/cleanup |
| `orphaned` | archive 无可匹配 registry/receipt identity | 人工绑定或隔离；禁止 cleanup |

`healthy` 只证明 archive 当前内容完整；它不单独授权删除 source/quarantine。cleanup 还需要成功的
restore-test、matched reconcile、未变化 plan 和明确授权。

## Restore-test

Restore-test 把 archive 解包到调用方提供的隔离临时 root，不触碰真实目标。它验证：

1. 解包路径没有 absolute path、parent traversal、device、unsafe link 或重复覆盖；
2. 成员集、逐项 size/hash 与 manifest 一致；
3. 恢复树 aggregate digest 与原 source snapshot 一致；
4. 临时 root 清理只作用于本 transaction 明确拥有的路径。

结果为 `not_run|passed|failed`。failed 会把 health 至少降为 corrupt 或 degraded，取决于内容证据。

## Reconcile

Reconcile 比较 registry、receipt、archive、quarantine 与目标：

- `matched`：所有 identity 与 digest 一致，无动作。
- `metadata_repaired`：内容一致，只修复可重建 metadata；必须记录 before/after digest。
- `action_required`：内容、owner 或范围不一致；只输出 blocker，不自动移动或覆盖。
- `not_run`：尚未执行。

UNKNOWN 外部状态先 readback，不重复 archive、restore 或 cleanup。
