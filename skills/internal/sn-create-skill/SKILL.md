---
name: sn-create-skill
description: "Govern Skill creation and lifecycle inside sn-workbench: Public basic contracts, internal Stage contracts, and existing project contracts. Do not install this creator as a public user-level Skill."
metadata:
  short-description: "治理 Workbench 三类 Skill 的创建、演进与投影"
  category: workbench
---

# sn-create-skill

`sn-create-skill` 是 sn-workbench 内部 Skill 生命周期 owner，统一管理三类 Skill 的 Source、注册、依赖、Stage 入口和 owned 投影。Public 产物必须自包含，但创建 owner 本身不对外开放。用户级通用创建使用宿主原生 creator。

它不是普通功能实现器，也不替业务 Skill 决定领域语义。请求对象不是 Skill 时，交给规划或实现
owner；请求对象是 Skill 时，本 Skill 对完整生命周期负责。

当 `sn-training` 委托 skill target 时，本 Skill 只消费已冻结 Candidate 与精确
`TargetChangePlan/v1`：修改限定的 Skill Source 和必要 control-plane/generated surfaces，执行目标 Skill
自身测试、`make skill` 与 `make skill check`，并以 `TargetExecutionReceipt/v1` 回报前后 hash 和回读。
学习判断、Candidate resolution、普通代码修改及 Git 交付仍不归本 Skill。

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。遵循 [三类 Skill 契约](references/workbench-skill-contract.md)。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-create-skill.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 输入

- 目标 Skill 的本地目录，或待创建目录的明确父目录与名称。
- 用户要解决的问题和最低可用行为；只有能力真实需要时才补充输入输出、副作用、恢复和完成信号。
- 当前宿主明确提供的加载、metadata 或投影约束；未提供时使用自包含默认。
- 需要发布准备时，提供 publisher、version、license 以及可选 repository、tag、capability。
- 修改任务还需要当前 Git 状态和现有调用面；不可读取时明确降级为文件级检查。

缺少会改变名称、目标目录、外部副作用或兼容性的关键信息时，每轮提 3 个问题；不足 3 个真实缺口
只问剩余项，不凑数。先通过读取当前资产和保守默认补齐事实，每题独立编号并说明影响和推荐；
回答后保留已确认内容并重检，部分回答不算全部闭合，直到当前 Skill 目标的信息足够。

触发后先简短说明使用 `sn-create-skill`、当前目标、修改/只读范围和准备检查。阶段变化与准备完成时
说明已检查什么、信息是否足够、剩余问题和下一步；默认不输出完整计划，用户明确要求全文才展开。
完整变更依据保留在当前任务或已回读的 owner 产物中，不以摘要假装已交付跨会话计划。
分别判断信息、授权和环境；只要求准备时不修改 Source，已授权演进时缺口闭合后继续修改、验证和回读，
不等第二次执行口令。只读“继续”和普通补充回答不扩大授权。机器 JSON/receipt 不混入用户提示。

## 核心原则

1. `SKILL.md` 是入口；Agent Skills core 只要求 `name` 与清晰的 `description`。标准可选字段允许存在，
   但核心行为不能依赖某个宿主的扩展字段。
2. Markdown 正文保持自由；内部必须有 Stage；Public 的 Stage 及其它 schema、script、test、receipt 按实际能力增加，
   不为统一外形制造空 contract。
3. Skill 应可作为一个目录复制；外部工具、网络、项目或宿主依赖可以存在，但必须显式说明，不能
   隐藏依赖固定用户名、私有模块或调用 cwd。
4. 业务 owner 决定 prompt、输出与完成语义；Host/Hub adapter 只做发现、装配、打包和分发。
5. 写操作必须继承用户或上游 workflow 的授权，不因 Skill 被加载、路由命中或模型置信度而扩权。
6. 先验证 Source，再做发布或投影；Source 合法不等于宿主已发现，也不等于获得 Verified 徽章。

完整分层规则见 `references/portable-skill-profile-v1.md`。

## 生命周期

严格按以下顺序工作；可以跳过不适用的变更动作，但不能跳过分析、复核和验证：

1. `ANALYZE`：读取入口、直接引用、脚本、测试、调用面和现有改动，形成边界与风险清单。
2. `DESIGN`：先定义最低可用行为，再只为实际能力补充 trigger、I/O、副作用、恢复和完成信号。
3. `CREATE | MODIFY | REFACTOR | RENAME | DEPRECATE | EVOLVE`：只改目标 Skill 所有的资产。
4. `REVIEW`：逐项核对 contract、依赖、路径、授权、幂等和兼容性。
5. `VALIDATE`：运行本 Skill 自身门禁、目标 Skill 的测试和必要的宿主检查。
6. `SYNC`：仅在已获安装/投影授权且宿主有明确 adapter 时执行；必须保护未知资产。
7. `FINALIZE`：回读最终文件与结果，报告已验证范围、未验证宿主和剩余风险。

详细状态和迁移规则见 `references/lifecycle.md`。

## 创建与修改

- 创建：按 `references/creation-workflow.md` 从最小 `SKILL.md` 开始，再按实际复杂度增加 references、
  prompts、schemas、scripts、tests 或 assets，禁止预先堆空目录。
- 修改：先保留原有有效能力和调用方，再修正 contract；去除某个宿主依赖时不能同时删掉业务能力。
- 重构：contract 不变时保持触发、输入、输出和失败语义兼容；contract 改变时显式列 breaking change。
- 改名：建立旧名调用面清单，原子更新入口、内部引用、测试和明确属于当前 adapter 的投影。
- 弃用：说明替代 owner、迁移步骤和移除条件；不能静默留下两个竞争路由。

## Stage 与 workflow

只有具备独立业务目标、独立输入输出、独立验证或恢复边界的复杂 workflow 才需要 Stage。prompt-only
Skill 不需要 Stage；普通解析、格式化、索引刷新、schema 校验和评测脚本也不是 Stage。完整规则见
`references/workflow-authoring.md`。

## 脚本边界

Skill-local 脚本只能实现本 Skill 专属的确定性能力，并从脚本自身位置解析资源。不得依赖调用 cwd，
不得把运行态写入 Skill Source。共享宿主能力通过显式 adapter 注入。详见
`references/script-ownership.md`。

## 验证

本目录携带的 validator 总是返回 Compatible、Portable、Verified 三层结果；默认只以 Compatible
作为退出码门禁：

```bash
.bin/agent_python -m skills.internal.sn-create-skill.scripts.validate_skill --skill-dir <target-skill-dir> --json
```

需要更高等级时显式增加 `--require-profile portable|verified` 和实际 capability。validator 不执行
不受信任代码；Verified 只表达静态资格，真正徽章还需要隔离测试或人工 evidence。验证矩阵见
`references/validation-gates.md`。

## 本地发布准备

在不连接真实 Skill Hub API 的情况下，可以生成确定性 ZIP 与 release metadata：

```bash
.bin/agent_python -m skills.internal.sn-create-skill.scripts.package_skill \
  --skill-dir <target-skill-dir> --output-dir <release-dir> \
  --publisher <publisher> --version <version> --license <SPDX-or-terms> --json
```

重复导出相同输入必须得到相同 digest；同一 output-dir 的 name/version 已存在但内容不同则拒绝覆盖。
`--skill-dir` 必须指向实际 Source 而不是投影 symlink，`--output-dir` 必须位于 Source 之外。

## 引用

- `references/lifecycle.md`：生命周期、兼容与回滚。
- `references/portable-skill-profile-v1.md`：开放格式、分层质量和 capability 条件规则。
- `references/creation-workflow.md`：创建和目录选择。
- `references/skill-contract.md`：通用 contract。
- `references/workflow-authoring.md`：Stage、prompt、schema 与 workflow。
- `references/script-ownership.md`：脚本、自包含和 adapter 边界。
- `references/validation-gates.md`：验证矩阵和完成门禁。

## 完成信号

- 目标 Skill 达到请求的 profile；Compatible 只要求标准入口和安全包边界。
- capability 触发的依赖、副作用、schema、测试、恢复或 readback 要求完整；不适用项不生成空章节。
- target-local validator 与适用测试通过；Verified 结论附带真实 evidence，未运行不能冒充通过。
- 若执行了宿主投影，完成原子写入与 readback，并证明未知第三方资产未被覆盖或删除。
- 若执行了本地发布准备，bundle、metadata、digest 一致且没有调用真实 Hub API。
- 最终交付列出变更文件、实际验证、未验证项和兼容性影响。
