---
name: sn-rules
description: "Safely inspect, validate, install, replace, remove, and restore local rule files under one explicit root with path confinement, secret checks, preview hashes, atomic writes, and readback. Does not decide rule semantics or broaden authorization."
metadata:
  short-description: "规则文件安全校验、写入、移除与恢复"
  category: workbench
---

# sn-rules

`sn-rules` 是 Workbench 内部规则文件 manager。它可以在任意项目或用户目录下，对调用方明确给出的一个
rule root 执行只读检查或受控 CRUD；它不判断规则内容在业务上是否正确，也不拥有路由、学习或实现
任务。上游 owner 负责提供已经审阅的候选内容和写授权。

当调用方是 `sn-training` 时，上游还必须提供已冻结的 `LearningCandidate/v2` binding 与精确
`TargetChangePlan/v1`。`sn-rules` 只把计划中的规则内容转换为自身 preview/apply 操作并返回路径、前后
hash 和 readback；规则语义提炼、三类回归判定及 Candidate resolution 仍归 `sn-training`。

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-rules.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 触发边界

- 使用：检查规则目录、验证候选规则、精确安装/替换一条规则、可恢复移除、恢复已归档规则。
- 不使用：设计规则语义、修改普通源码、批量清空目录、改变文件权限、扫描整台机器。
- 若目标不是明确 rule root，或候选内容仍需业务判断，转交相应领域 owner。

## 输入

- canonical `root`：本次唯一 rule root。
- 精确 relative target；禁止绝对路径、`..`、空路径和 symlink target。
- apply 需要本地 candidate file；remove 需要显式 archive root；restore 需要明确 archive file。
- 写动作继承当前任务授权；工具的 `--allow-write` 与 preview hash 是机器门禁，不产生授权。

## 执行

本仓库规则优先走 `.bin/agent_python sn-rules`；本目录的 `scripts/rules.py` 保留显式 root 的受控文件操作，仍须先解析 Stage：

```bash
.bin/agent_python -m skills.internal.sn-rules.scripts.rules --root <rule-root> status
.bin/agent_python -m skills.internal.sn-rules.scripts.rules --root <rule-root> check
.bin/agent_python -m skills.internal.sn-rules.scripts.rules --root <rule-root> list
.bin/agent_python -m skills.internal.sn-rules.scripts.rules --root <rule-root> apply \
  --source <candidate-file> --target <relative-target>
.bin/agent_python -m skills.internal.sn-rules.scripts.rules --root <rule-root> remove \
  --target <relative-target> --archive-root <archive-root>
```

写命令第一次只返回 `status=preview` 和 `preview_sha256`。确认 preview 仍在原授权内后，以同样参数增加
`--allow-write --expected-preview-sha256 <hash>`。hash 同时绑定目标写前的 absent/content digest；任一
输入或目标状态变化都会在写前失败。

## 验证门禁

- root、target、source 和 archive 必须真实解析；target 始终留在 root 内。
- 逐级拒绝 target/archive 路径中的 broken/escaping symlink；拒绝超过 2 MiB 的候选、非普通文件、NUL、private key、常见明文凭证
  和不受支持的扩展名。
- apply 使用同目录临时文件、flush、`fsync` 和原子替换；完成后回读 SHA-256。
- remove 不直接删除，原子移动到显式 archive root；restore 仍需 preview hash，并拒绝覆盖现有 target。
- receipt 只包含路径、动作、hash 和状态，不复制规则正文或 secret。

## 安全边界

- 不递归删除，不跟随 symlink，不修改 root 之外文件，不采用未知投影。
- 不自动创建写授权，不执行网络调用，不运行候选规则，不修改宿主配置。
- partial/failed 写入必须准确报告；不能把 preview、accepted 或 archive created 当作最终 readback。
- training handoff 不得扩大 `target_refs`；目标有既存未提交改动时阻断，不覆盖用户工作。
- 宿主可以提供 journal、project binding 或安装入口，但 adapter 不得改变上述门禁。

## 输出与完成

输出符合 `schemas/rule-operation-receipt.schema.json` 的 JSON receipt。只读命令完成于受限 inventory 或
校验结果；写命令完成于原子动作、目标/归档 readback 与 receipt 一致。任何失败均不得报告成功。

## 验证

```bash
python3 -m py_compile <sn-rules-dir>/scripts/rules.py
PYTHONPATH='' python3 -m unittest discover -s <sn-rules-dir>/tests -p 'test_*.py'
```
