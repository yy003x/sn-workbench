# Portable Skill Lifecycle

## 状态

| 状态 | 必须产物 | 退出条件 |
|---|---|---|
| ANALYZE | 当前 contract、调用面、风险和工作树边界 | 目标与 owner 唯一 |
| DESIGN | 最低可用行为与 capability 触发的附加 contract | 可由第三方复核 |
| CHANGE | 最小一致变更 | 所有直接引用同步 |
| REVIEW | contract 与兼容性 finding | 无未处理 blocker |
| VALIDATE | profile、命令、结果和适用范围 | 请求等级的必要门禁通过 |
| SYNC | adapter receipt 和 readback | 目标与 receipt 一致 |
| FINALIZE | 变更、证据、未完成项 | 完成信号齐全 |

## 变更规则

- `CREATE`：只有在新能力具有稳定触发边界且没有现有 owner 时创建。
- `MODIFY`：保持原能力默认可用；删除能力必须来自明确目标，而不是为了通过便携性检查。
- `REFACTOR`：结构变化不能改变可观察 contract；用旧 fixture 证明兼容。
- `RENAME`：同时处理名称、frontmatter、引用、测试、catalog metadata 和 owned projection。
- `move` 只改变同一身份允许的 Scope/Project；跨 wb-/sn- 分类必须走完整 RENAME 批次，不允许仅移动目录绕过前缀、Stage 和依赖检查。
- checkout 更名使用显式 `relocate-projections --previous-root <absent-old-root>` 预检；所有原 manifest 和实际链接匹配后才加 `--allow-write`。它只更新 target 坐标，随后执行普通 sync 校验和修复 source 链接。
- `DEPRECATE`：保留明确迁移窗口、替代目标与终止条件。
- `EVOLVE`：新增 contract 版本时说明消费者如何选择和迁移。

## 失败与恢复

- 分析或设计不完整：停止写入，保留 blocker。
- 文件写入中断：回读目标目录，继续缺失部分；不得假设整批成功。
- validator 失败：定位到具体 contract 字段，不通过弱化断言规避。
- adapter 投影中断：只回滚本次 receipt 明确拥有的目标，保留未知资产。
- 宿主不可用：Source 验证可以完成，但必须把 host discovery 标记为未验证。

生命周期完成以请求 profile 的 Source 结果、适用 tests 和必要 readback 为准，不以“已生成文件”或
“命令已启动”为准。prompt-only Skill 没有 tests 时应报告“不适用”，不能伪装成测试通过或失败。
