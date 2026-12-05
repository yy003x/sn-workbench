# Workbench Skill Source

本目录保存 sn-workbench 内部 `sn-*` Skill；全部采用 Stage 契约，业务入口绑定到 owner-local Stage。
Stage 可以由确定性代码或 Agent 执行，不等于模型调用。公共 `wb-*` Source 位于 `skills/public/`。

Workbench Skill 可以依赖 Workbench 或 Public，不得依赖任何具体 Project。结构、Scope、dependency
与 Projection lifecycle 统一由 `sn-create-skill` 管理。当前分类和入口规则见
`sn-create-skill/references/workbench-skill-contract.md`；唯一人工注册表仍是 `configs/skills.yaml`。
