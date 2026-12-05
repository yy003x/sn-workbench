# wb-instruction Examples

示例只说明语义边界，不要求逐字复制。

## 正例 1：局部整理

原始输入：

> 把这段重复代码整理一下，别动接口，也别影响其他功能，改完测试下。

正确 Instruction 应表达：

- Objective：整理目标范围内的重复实现。
- Deliverables：完成范围内修改并提供验证结果。
- `MUST` 保持公开接口和范围外行为不变。
- `SHOULD` 优先复用现有抽象和最小改动。
- Validation：执行与改动直接相关的最小有效测试。
- Done When：重复实现完成收敛且相关验证通过。

不得自行指定目录、重构拓扑、框架或提交动作。

## 正例 2：条件判断

原始输入：

> 属于 Skill 就放 Skill，简单脚本放 scripts，schedule 只负责触发。

正确 Decision Rules：

```text
IF 目标属于可复用且有独立业务契约的能力
→ 归入 Skill

IF 只是确定性的独立操作
→ 按当前仓库的真实落位规范选择 script 或 app

IF schedule 只承担触发职责
→ schedule MUST NOT 承载业务逻辑
```

这里没有实施顺序，也不假定当前仓库一定存在某个目录。

## 正例 3：只读 Review

原始输入：

> 看看这个反馈说得对不对，只分析，不要改。

正确边界：

```text
Deliverable = evidence-backed conclusion
Interaction boundary = read-only
MUST NOT modify source, config, data, Git or remote state
```

不得把“分析反馈”升级成修复任务。

## 正例 4：需要澄清

原始输入：

> 把旧数据清一下。

正确结果：

```markdown
# Task Instruction

Status: NEEDS_CONFIRMATION

## Confirmed Understanding

需要处理一批当前被称为“旧数据”的数据，但范围和处置方式尚未确定。

## Blocking Questions

1. 要处理哪一处数据、怎样定义“旧”？这决定处理范围，建议限定明确目录或数据集合与时间条件。
2. 目标是可恢复归档还是永久删除？这决定副作用，建议优先可恢复归档。
```

此例只有两个真实缺口，不为了每轮 3 个问题补无关问题。有三个及以上独立缺口时先问三个，
回答后保留已确认内容，再按剩余缺口继续追问；信息足够时说明已完成的检查，不再追问。

## 相邻 Owner 分界

| 输入 | Owner |
|---|---|
| 把这段需求整理成 Task Instruction | `wb-instruction` |
| 给这个需求出执行计划 | `wb-plan` |
| 优化 `wb-plan` 的 prompt | Host 的 Skill lifecycle owner |
| 把“优化 `wb-plan` 的 prompt”整理成任务指令，不修改 | `wb-instruction` |
| 把这个 bug 修掉 | `wb-work` |
| 分析这个 bug 为什么发生 | `wb-repo` |

## 反例

- 用户没提 Redis，却在 Requirements 中加入“使用 Redis”。
- 用户只要求 review，却加入修改、测试、commit 和 push。
- 把推测的文件路径、模块或当前行为写成已验证事实。
- 输出 Step 1、Phase 2、任务依赖和时间安排。
- 为简单任务输出所有章节，并用空话填满无内容章节。
- 用户同时要求“保留旧接口”和“删除旧接口”时自行折中。
- 把 `Status: READY` 当作 execution grant 或完成底层任务的证据。
- 用户已经给出完整 Instruction，仍重新解释并改变其 MUST / MUST NOT 强度。
