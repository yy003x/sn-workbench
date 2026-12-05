# 实现约定

## 开始前

- 查看 `git status --short`，识别本轮文件与无关脏改。
- 回读用户目标、相关代码、配置、规则、测试及已确认 design。
- 只在复杂或有分叉的任务中给 Execution Preview；明确小改不制造额外流程。
- 按 `SKILL.md#执行准备与交互` 先提示已触发的能力和当前目标，再主动检查信息、授权与环境。
- 缺口先自主取证；仍需用户决定时每轮提 3 个问题，不足 3 个只问实际缺口，回答后继续检查。
- 有 ready Plan 就直接使用；无 Plan 的简单任务整理闭合任务说明，不强制补 Plan 或 Instruction。
- 准备完成只给简短状态与证据；已获实施授权则继续，未获授权或明确先别改则保持非变更状态。

## 最小实现

- 新依赖：先确认标准库或已有依赖不能覆盖。
- 新文件：先确认现有 owner 清晰的文件不能承接。
- 新抽象：只有一个实现或调用方时优先内联。
- 新配置：只有当前确实有人需要调整时才加入。
- 新 wrapper：只做转调时优先直接调用已有入口。

最小性不能用于省略安全、数据损失防护、用户明确行为和必要验证。

## 兼容意图门禁

- 用户明确说“不要兼容旧版”“直接覆盖”“只保留当前方案”或同义表述时，把它记为负向验收条件；默认不得新增 migration、legacy alias、archive、双写、fallback 或兼容 wrapper。
- 兼容意图未明确时，优先实现当前目标所需的最小行为；可以说明兼容选项，但不得静默扩大为兼容工程。
- 安全与数据损失门禁不因“直接覆盖”而失效。不可恢复的用户数据删除、凭据替换、远端写入或历史改写必须由当前执行授权域及目标 contract 明确覆盖，并完成 preview/backup/hash/readback 等机器门禁；已覆盖时不重复对话确认，未覆盖或范围变化时停止。可恢复备份只服务于安全，不对外形成旧行为兼容面。
- 若当前唯一 `wb-plan` source of truth 与用户本轮兼容意图冲突，停止受影响实现并交回 `wb-plan`
  做 minimal invalidation，不自行折中；Skill source 则交回当前 Host 的 Skill lifecycle owner。

## Owner 交接

- 缺仓库事实或根因：`wb-repo`。
- 缺普通架构决策或规划：`wb-plan`；业务对象是 Skill：当前 Host 的 Skill lifecycle owner。
- 实现完成后的独立只读检查：`wb-repo mode=review`。
- Git 暂存与提交：当前 Host 或 repository 的 Git owner。
- 任务记录：当前 Host 可选的 finalization/audit owner。
