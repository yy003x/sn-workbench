# Lifecycle Operation Contract

## Registry preflight

- 每个 root id、absolute realpath、role、owner 和 allowed action 唯一且完整。
- selected root id 必须存在；selection path 使用安全 POSIX relative path。
- source、archive、quarantine、state roots 不得相同或互相包含。
- filesystem root、用户 home 本身、symlink escape 和未登记 target 必须 fail closed。
- archive 与 quarantine 永不进入普通 source inventory。

## Preview 与 plan binding

preview 的 canonical plan 包含 registry digest、selection、before snapshots、每个动作、目标、理由、恢复
策略和排除项。archive、restore、cleanup 输入必须携带完全相同的 plan digest；apply 前重新计算，变化
时返回 `scope_changed`，不能静默扩缩 selection。

## Snapshot

snapshot 至少包含 entry count、total bytes 和 aggregate SHA-256。aggregate 按稳定 relative path 顺序
组合类型、路径、size 和 content hash；不跟随 symlink。只记录 mtime 而不计算内容 hash，不能支持
archive health 或 cleanup。

## Archive publication

payload 与 manifest 先写事务临时位置；检查通过后原子发布。manifest 包含 contract version、archive
id、source root id、source snapshot、成员表、创建时间、工具版本和恢复位置。archive 发布成功后仍要
readback；source disposition 必须等到 readback 后执行。

## Partial side effect

任何 partial receipt 都列出 applied、rolled_back、仍在 source、已在 quarantine 和已发布 archive。
回滚只处理当前 transaction receipt 明确拥有的 target，不删除同名未知资产。恢复后重新 doctor，只有
receipt 与实际 filesystem 一致才可继续。

## External adapter

宿主 adapter 可以从自己的项目注册、producer catalog 或 retention policy 生成 RegisteredRoot 和
candidate reason，也可以提供 archive transport。adapter 不能注入未登记 path、改变 plan digest、
跳过 checksum/restore-test/reconcile，或把 owner 建议当作删除授权。Source contract 与 adapter receipt
分开验证和报告。
