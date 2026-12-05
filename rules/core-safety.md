# 安全边界规则

本规则持续有效。命中禁止项时立即停止；命中受控动作时先校验当前执行授权域和 owner contract，不把动作类型本身等同于新的人工确认。

## 禁止

- 不写入或输出 token、secret、webhook、cookie、private key、账号密码、完整 JWT、`open_id`、`chat_id`。
- 不把完整原始对话、Provider transcript、运行日志或事件流写入长期资产。`sn-finalize` 只可把与当前任务直接相关且安全脱敏后的用户文本或图片解析内容、结构化任务摘要、便携 Git 证据和必要决策上下文写入 Git 跟踪的 `history/tasks/`；不得扩展成会话、图片、代码或 diff 副本。
- 不绕过 manager 直接写 knowledge、learning、fact owner 声明的事实源。
- 没有用户当前执行意图或已授权上游 workflow 的明确委托时，不发布到外部平台、不群发、不调用远端写入 API；skill 路由命中或模型判断不能产生授权。
- 不使用 `git reset --hard`、`git checkout -- <file>`、`git clean`、rebase、force push，除非当前执行授权明确包含精确目标和恢复 / lease 策略。

## 受控动作与授权继承

- 删除、覆盖、批量移动、权限扩大、远端写入、正式发布、Git 历史改写、正式 KB 重建、GC、批量 ingest 或跨项目数据迁移，必须匹配当前 `objective + project + target + data boundary + audience/actor + declared side effects + risk grant`。
- 用户已明确要求执行完整 workflow，且 contract 已声明上述动作、目标和完成条件时，授权覆盖同一范围内的连续 owner handoff、preview、机器写门禁、执行、有限重试、验证、readback 与收尾；不得逐步重复询问。
- `--allow-write`、`--confirm`、`--confirmed`、etag/hash、idempotency key、receipt 与 readback 是不可省略的机器门禁。它们校验动作是否匹配授权，不代表必须新增一次用户对话确认。
- 目标、project、target、audience/actor、数据边界、权限、内容类型或不可逆副作用超出原授权时必须停止并请求新授权；可从 canonical config 唯一解析且未改变风险的细节不构成扩权。
- 修改核心规则、安全规则、事实源 owner、project scope 或长期 Agent 行为，需要用户明确的规则 / 设计 / 学习执行意图、精确 scope 和验证方式；本次 workflow 已具备这些条件时不再逐文件确认。
- OAuth、登录、验证码、系统授权页和 contract 标记为不可代理的人类决策必须由用户本人完成，Agent 不得代办。

## 写入规则

- 写操作前看 `git status --short`，声明 task-owned 文件并保护无关改动。
- 项目写入必须解析到 project id；沉淀数据和运行态落点由 project scope 与 skill data contract 解析，不在规则中猜测路径。
- Workbench `runs/` 只保存 manager 与业务流程活动状态。skill 写入事务通过 `apps.workspace.run_journal` 放在 `active/<run-id>/`，`finish()` 后必须删除。Agent run、session、history、state 与 memory 由 `sn-cli` 管理在 `~/.sn/`，Workbench 不直接读写。完整契约见 `rules/runs-write.md` 与 `rules/runs-write-mandatory.yaml`。
- Workbench 任务级语义快照由 `sn-finalize` 写入 Git 跟踪的 `history/tasks/`；pending 视图直接从 TaskRecord 即时派生，不单独落盘。并发写锁位于 `runs/global/wb-finalize/state/.task-history.lock`，仅用于本机运行时协调；两类数据都不读取或复制 `~/.sn` 数据。
- `knowledge/` 正式写入走 knowledge manager；learning 正式写入走 `sn-learning` manager；rules 走 `sn-rules`；其它 owner-managed 数据使用其公开入口。
- 无 `--allow-write` 的写命令必须 dry-run 或失败；当前 workflow 可以在授权域内自动携带机器门禁。

## Agent Runtime 权限

- Skill 声明任务预期读取、写入或外发的内容、授权维度、机器门禁和完成信号；这些描述是 Agent 行为 contract，不是 sandbox 的机器权限定义。
- 调用模型或 Agent CLI 时，model、reasoning、sandbox、approval 及 provider 专属参数统一由 `~/.sn/configs/*.json` 中的 `sn-cli` profile/preset 声明。
- Workbench wrapper 只调用 `sn-cli` 的公开 profile、task、turn、session、history 和 command 契约；不得自行拼 provider binary/argv、绕过 profile 注入 secret，或直接读写 `~/.sn`。
- 不根据“分析”“不修改文件”等 skill 文案自动推导 runtime sandbox；模型仍必须遵守 interaction mode、当前执行授权域、skill contract 与机器门禁。

## Git

- 暂存只限本轮文件；不混入无关脏改。
- 默认不 push；当轮执行授权或专属 workflow 明确包含远端 Git 交付时，由对应 owner 完成目标校验和 readback。
- commit message 用中文 Conventional Commits，禁止无信息量主题。

## 验证

- 修改规则、脚本、共享 Python 入口或目录契约后，按本轮显式文件集运行 validation selector 的最小必要验证；不把无关工作区改动带入验证。
- 影响 core 规则、根目录规则或主验证脚本时，selector 至少给出 `contract` 级验证；仓库级 `bash scripts/validate.sh --quick` 仅由用户、初始化、CI、发布门禁或显式 `--full-repo` 请求触发。
- 验证失败必须停止并说明失败命令和剩余风险；已有安全恢复路径时可在原授权域内 focused fix 后重验。
