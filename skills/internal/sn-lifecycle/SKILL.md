---
name: sn-lifecycle
description: "Manage explicit registered data roots through inventory, recoverable lifecycle plans, archive and restore, health verification, and indexed owner handoffs. Not for arbitrary deletion, unregistered paths, semantic learning, or repository refactoring."
metadata:
  short-description: "登记数据根的盘点、归档、恢复与健康核验"
  category: workbench
---

# sn-lifecycle

`sn-lifecycle` 是自包含的数据生命周期 owner。它只处理调用方显式登记的 filesystem roots，
提供 inventory、preview、recoverable archive、restore、doctor、reconcile 和受严格门禁保护的 cleanup。
它不假设某个仓库结构、项目注册表、固定 cwd、调度器或私有 runtime。

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-lifecycle.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 何时使用

正向触发：

- 盘点一个或多个明确登记 root 的文件数、大小、当前性和 aggregate digest。
- 预览可归档对象、保留对象、blocked 对象和精确恢复路径。
- 按未变化的 plan 把选中数据归档，并验证 manifest、payload checksum 和 readback。
- 从一个明确 archive 恢复到空目标，并验证恢复结果。
- 检查 archive health、restore-test 或 receipt/实际文件不一致并 reconcile。
- 清理已经隔离且具备可恢复证据的 quarantine 对象。

不要使用：

- 扫描未登记路径、整个 home 或 filesystem root。
- 删除源码、改 Git 历史、重构仓库或判断业务资料是否仍有价值。
- 替 knowledge、task-history、producer 或 run owner 决定 retention 语义。
- 把模型建议、高置信度、scheduler 启用或 Skill 路由当作移动/删除授权。

显式调用只选择 owner。archive、restore、quarantine 和 cleanup 都必须继承用户或上游 workflow 的
写授权；读取 inventory 不会自动升级为写入。

## RegisteredRoot/v1

所有请求先声明 `registered_roots`：

- `root_id`：请求内唯一 id。
- `path`：显式绝对本地路径，不从 cwd 或环境猜测。
- `role`：`source|archive|quarantine|state`。
- `owner`：对该 root 的业务 owner 标识。
- `allowed_actions`：该 root 明确允许的动作。

root 在 preflight 时使用 realpath 回读；拒绝 filesystem root、用户 home 本身、root 互相嵌套、
symlink escape，以及把 archive/quarantine 当普通 source。未登记路径永远不是候选。

请求结构见 [`schemas/lifecycle-request.schema.json`](schemas/lifecycle-request.schema.json)。宿主可把
Workbench 或其它项目的数据登记转换成 RegisteredRoot，但这种 binding 只是外部 adapter；不能改变
本 Skill 的安全、授权、receipt 或恢复 contract。

## 操作与工作流

### inventory

只读列举 selected roots，记录 entries、bytes、mtime window 和 aggregate SHA-256。活动锁、临时事务、
symlink 和 adapter 声明的 active objects 默认排除。超出 `max_entries` 时返回 blocked，不截断后声称完成。

### preview

基于同一 registry snapshot 和 inventory 生成精确 plan：每个对象标记
`keep|candidate|archive|observation|blocked`，说明 owner、理由、before digest、目标 archive 和恢复位置。
preview 不移动数据；输出 canonical `plan_digest` 供写操作绑定。

### archive

1. 重新计算 registry digest、selected source snapshot 和 plan digest；任一变化即阻断。
2. 在 archive root 的事务临时位置创建 payload 与 manifest。
3. 校验完整成员集、大小、每项 hash、payload hash 与 manifest hash。
4. 执行隔离 restore-test（启用时），并记录恢复树 aggregate digest。
5. 原子发布 archive；只有 readback 健康后，才按 plan 保留 source 或移动到 quarantine。
6. 任何中断先回读：未发布临时 archive 可清理；已发布但 source 未移动则复用；部分移动则按 receipt 回滚。

### restore

只接受明确 `archive_id`、source target root 和相对目标。archive 必须为 `healthy`；目标冲突时 fail
closed。恢复到临时目录，校验 manifest 和 aggregate digest，再原子放入空目标并做最终 readback。

### doctor 与 reconcile

doctor 只读检查 registry、manifest、payload、receipt、quarantine 与目标之间的关系。reconcile 从实际
文件重新计算证据：一致时标记 `matched`；只缺可重建 metadata 时可在已有写授权下修复并标记
`metadata_repaired`；内容不一致时标记 `action_required`，不得自动覆盖。

### cleanup

cleanup 保留原有瘦身能力，但不是 archive 的隐式尾步骤。它只能删除精确 quarantine selection，并
要求 archive `healthy`、restore-test `passed`、reconcile `matched`、plan 未变化及单独覆盖 cleanup 的
授权。删除前再次比对成员、size 和 hash；失败项保留在 quarantine。

## Archive health

状态和迁移详见 [`references/archive-health.md`](references/archive-health.md)：

- `unverified`：已发现或已创建，但必要检查尚未全部执行。
- `healthy`：manifest、payload、成员集、size 和 checksum 全部匹配。
- `degraded`：内容 checksum 有效，但非内容 metadata/readback 不完整；不可 cleanup。
- `corrupt`：checksum、成员或 restore 内容不一致。
- `missing`：manifest 或 payload 缺失。
- `orphaned`：archive 存在，但没有可匹配的 registry/receipt identity。

只有确定性检查可以改变 health。模型可以提出调查建议，不能把 archive 标成 healthy。

## Receipt、恢复与幂等

每次操作输出 [`schemas/lifecycle-receipt.schema.json`](schemas/lifecycle-receipt.schema.json)，记录：

- transaction、registry digest、plan digest、实际 targets/actions 和 before/after snapshot；
- archive identity、manifest/payload checksum、health、restore-test 与 reconcile；
- validation、最后验证通过的 checkpoint 和 unresolved。

幂等 identity 为 `transaction_id + registry_digest + plan_digest`。恢复时先读 receipt 和实际 filesystem，
再从第一个缺失 checkpoint 继续；不能把 accepted、started、archive file exists 或 reused 当作 success。
写失败区分 `invalid_input`、`scope_changed`、`blocked_dependency`、`archive_corrupt`、
`restore_conflict`、`validation_failed` 和 `partial_side_effect`。

## 确定性验证

```bash
.bin/agent_python -m skills.internal.sn-lifecycle.scripts.validate_contract request.json --kind request --json
.bin/agent_python -m skills.internal.sn-lifecycle.scripts.validate_contract receipt.json --kind receipt --json
python3 -m unittest discover -s tests -p 'test_*.py'
```

validator 只读取 contract，不执行 inventory、归档、恢复或删除；可以从任意 cwd 用当前 Skill 副本中
脚本的绝对位置运行。完整操作要求见
[`references/operation-contract.md`](references/operation-contract.md)。

## 完成信号

- registry、selection 与 plan identity 在 apply 前后保持一致，所有 target 都位于登记 root 内。
- inventory/preview 没有 filesystem mutation；超限和排除项被明确报告。
- archive success 对应 `healthy` archive、匹配 checksum、manifest 和 readback。
- restore success 对应空目标、匹配 aggregate digest 和最终 readback。
- cleanup 仅作用于精确 quarantine，且具备 healthy + restore-test + reconcile 证据。
- partial/blocked/failed receipt 列出实际副作用、rollback/readback 和未完成项，cursor/状态不会越过失败对象。
