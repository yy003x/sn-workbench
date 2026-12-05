# Creation Workflow

## 1. 确认目标

先写清用户要重复使用的能力和最低可用行为。正向/负向样例、相邻 owner 与完成信号是复杂路由或
workflow 的设计工具，不是所有 Skill 的创建门槛；简单 Skill 有一个清楚例子即可开始迭代。

## 2. 选择名称与目录

- 名称使用小写字母、数字和连字符，简短表达动作或对象。
- 避免 `helper`、`misc`、`utils`、`processing` 等不能区分意图的词。
- 目录名与 frontmatter `name` 一致。
- 平台 Source 位于 `skills/public/`、`skills/internal/`；项目 Source 位于 `<project-id>/skills/`；Projection 名保持既有 identity。
- 专属注册配置写入当前 Source 的 `config/workbench.yaml`，并显式加入全仓 `config_sources` 清单；共享配置按三类 Skill 契约的使用范围落位，不创建重复注册或空共享配置。
- `agents/openai.yaml` 的 `interface.display_name` 与目录、`name` 相同，保留其它 UI/policy/dependency 字段。
- Public 使用 wb-* / basic；内部使用 sn-* / stage；Project 可选 basic、stage 或 local，不派生新框架。
- Public/basic 默认只创建 `SKILL.md`；内部必须同时提供真实 `stages.yaml` 与注册表 `entry_stages`。
- 内部创建通过 `.bin/agent_python sn-create-skill create --scope workbench --name sn-... --stages-file <reviewed-owner-dir>/stages.yaml ...`。

## 3. 定义最小内容

所有 Skill 必须回答：

- 它做什么、什么时候使用？
- Agent 被调用后至少要遵循哪些指令？

存在对应能力时才增加：

- 路由容易冲突：不触发条件与相邻能力；
- 机器消费者：输入、输出、schema 与 contract version；
- scripts：依赖、执行方法、失败和测试；
- 本地或远端副作用：授权、target、重试、恢复与 readback；
- 多状态 workflow：Stage、checkpoint 与完成信号。

## 4. 选择资产

```text
<skill>/
  SKILL.md
  references/   # 需要按需读取的长 contract
  prompts/      # 稳定模型任务
  schemas/      # 机器可校验 I/O
  scripts/      # skill-local 确定性能力
  tests/        # contract、fixture、失败路径和便携性
  assets/       # 产物模板或静态资源
```

不创建空目录，不把运行日志、缓存、用户数据或宿主会话写入 Source。

## 5. 按能力验证

所有 Skill 运行 Compatible validator。prompt-only Skill 可以没有 tests；有脚本时增加适用 smoke/test，
有 schema 时验证正反 fixture，有副作用时覆盖授权拒绝、部分失败和 readback。没有对应能力时不创建
空测试和伪造 evidence。

## 6. 复核与交付

运行请求 profile 的 validator 和适用测试，回读最终目录。需要开放分发时可生成本地确定性 bundle
与 release metadata；真实 Hub 发布、宿主安装和投影都是独立 adapter 步骤，只有获得授权并能保护
未知资产时才执行。
