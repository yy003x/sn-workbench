# 验证约定

默认根据本轮 task-owned 文件、目标行为和目标 repository 自己提供的测试入口，选择最小必要的
tests、lint、build 或 smoke。验证命令必须能直接证明对应 acceptance，不以模型审查代替真实命令。

原则：

- 用户明确指定且安全可运行的测试、lint、build 或 smoke 优先。
- 未命中专项测试的文本变更至少检查 diff whitespace，并明确报告未覆盖的行为。
- 仓库级全量验证只用于用户明确要求的仓库健康验收、CI、初始化或发布门禁。
- 失败后先判断是否由本轮引入；能在授权范围内修复则修复并重跑。
- 无法运行时说明缺失依赖、权限、服务或数据，不把未验证写成通过。
- Host 提供的 validation selector 可以作为优化，但不能成为本 Public Skill 的 correctness dependency。

复杂改动可把实际 diff 和验证结果交给 `wb-repo mode=review`；模型审查不能替代真实命令。
