# Portable Skill Profile v1

本 Profile 是 Agent Skills 开放格式之上的作者与发布质量约定，不替代上游规范，也不规定 Skill Hub
或 Host 必须使用哪个发现目录。目标是让简单 Skill 保持简单，让额外要求只由真实能力和所需可信度
触发。

## 1. Compatible：最小发布门槛

MUST：

- 一个目录中存在 `SKILL.md`，YAML frontmatter 至少包含合法 `name` 与 `description`；
- 目录名与 `name` 一致，包内引用真实存在且不能路径逃逸；
- 不包含高置信度 secret、私钥或不可公开的本机数据；
- 公开分发时由发布层记录 publisher、version、license 与不可变 artifact digest。

Markdown 正文没有强制章节。prompt-only、创意型、实验型或 Host-specific Skill 均可达到 Compatible；
Host-specific 只需诚实声明 compatibility，不能伪装成通用能力。

## 2. Portable：可选质量等级

SHOULD：

- 说明何时使用；只有相邻能力容易冲突时才说明不适用场景；
- 相对资源留在 Skill 根内，外部命令、环境变量、网络、项目或 Host 依赖显式说明；
- 不依赖固定用户名、调用 cwd、不可获得的私有模块或某个 Host session；
- Host 扩展 metadata 不改变核心业务语义，缺失时仍能由兼容 Agent 理解；
- 在多个目标 Host 上做 smoke 时记录版本和实际发现结果。

Portable finding 默认是 warning，不阻止 Compatible 发布。发布者或仓库 policy 可以显式要求它。

## 3. Verified：可选可信等级

Verified 不是更复杂的文件格式，而是 evidence 等级。静态 validator 只能判断候选资格；徽章必须由
隔离测试、人工 review 或 Hub pipeline 的实际结果授予。validator 输出固定标记
`assurance=static`，不得把其中的 `profiles.verified=pass` 单独展示成 Hub Verified 徽章。

| capability | 只在命中时增加的要求 |
|---|---|
| `prompt-only` | 无额外机器 contract；有 evaluation 时可提升可信度 |
| `bundled-scripts` | 依赖说明、可执行 smoke 和适用测试 |
| `machine-output` | 稳定格式；存在机器消费者时使用 versioned schema |
| `filesystem-write` | 明确 target、覆盖策略、验证与恢复 |
| `network` | compatibility、凭证来源与数据边界 |
| `git-write` | 精确范围、提交结果 readback；不得隐式 push |
| `remote-write` / `publish` | 授权、目标/接收方、幂等 identity、readback |
| `delete` | 精确对象、可恢复策略或明确不可逆风险 |

未知 capability 可以保留在发布 metadata；validator 不应因词表未收录而拒绝创新能力。

## 4. 不作为开放准入门槛

- 固定数量的正向/负向样例；
- 必须存在相邻 owner、Stage、prompt、schema、script、test 或 receipt；
- Workbench project、routing、grant、profile、`sn-cli` 或数据目录；
- 特定 Host 的工具名、前缀、frontmatter 扩展或安装目录；
- 为了模板完整而生成的空章节和空目录。

这些能力可以由具体仓库作为更严格的本地 policy，但不能冒充 Agent Skills 通用标准。

## 5. Source、Hub 与 Host 分层

```text
Skill Source: SKILL.md + 按需资源
  -> Validation: Compatible / Portable / Verified candidate
  -> Release adapter: deterministic bundle + release metadata
  -> Hub: registry、search、immutable versions、trust badges
  -> Host adapter: 安装或投影到该 Host 实际发现的位置
```

Hub metadata 不进入核心 `SKILL.md`：publisher、version、license、repository、tags、capabilities、
artifact digest 和 verification evidence 由发布记录持有。当前本 Skill 只生成本地 bundle/metadata，
不连接、模拟或声明任何真实 Skill Hub API。
