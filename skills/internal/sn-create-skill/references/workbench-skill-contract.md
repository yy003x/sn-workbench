# Workbench Skill 分类与入口契约

Owner：sn-create-skill。唯一全仓配置清单：`configs/skills.yaml`；字段由清单指向的 owner 配置唯一持有。

## 三类 Skill

| Scope | Source / 身份 | contract_mode | 依赖 |
| --- | --- | --- | --- |
| public | `skills/public/wb-*/` | basic | 自包含，可声明其它 Public 依赖 |
| workbench | `skills/internal/sn-*/` | stage | Public、Workbench |
| project | `<project>/skills/<skill>/` | basic、stage 或 local | Public、Workbench、同 Project |

平台 Source 在 `skills/public/`、`skills/internal/`；项目 Source 在 `<project>/skills/`，不保留旧根兼容 Source。
`internal` 是目录名，既有 `structure.scope=workbench` 语义不变；`public/internal` 不可用作 project id。
Skill 目录名、frontmatter `name`、registry key、既有 Projection basename 必须一致；
Codex 的 `agents/openai.yaml#interface.display_name` 同样使用这个简称，不使用额外长名或中文别名。
没有 UI metadata 的外部基础 Skill 可由 Host 回退到 `name`；本仓创建器生成一致的 UI metadata。
迁移只修改 Source 坐标和 owned symlink 的目标，不重命名 Projection，不创建旧根兼容 Source。

基础语义契约说明职责和边界、输入、输出、授权与副作用、完成与失败。自然语言正文不强制固定章节，
简单 Skill 不要求 JSON、Stage 或 receipt。Public 可以带正式 Stage，但不能因此依赖私有 adapter。

内部 Skill 所有业务入口均绑定 owner-local `stages.yaml`；注册表的 `entry_stages` 映射入口到 Stage。
Stage 是可独立管理、验证的业务边界，不等于模型调用；普通函数、help/version、单元测试不单设 Stage。
确定性 Stage 由代码执行，不生成 Agent executor，也不经过模型调度器。Stage 不写 profile/provider。

Project 可以选择现有基础契约、Stage 契约或仅服务本项目的最小实现，不能派生第四套治理框架。
项目专属业务 schema、字段和验收规则不是新框架。旧 Project 未声明 mode 时保持 local，不自动升级。

## 配置归属与装配

- 跨项目或跨类别的配置保留 `configs/`；全仓路由与显式配置清单保留 `configs/skills.yaml`。
- 两个以上内部 Skill 共用的配置使用 `configs/sn-<domain>.yaml`；两个以上 Public Skill 的 Host 配置使用 `configs/wb-<domain>.yaml`。
- 同一项目两个以上 Skill 共用的配置放 `<project>/confs/<domain>.yaml`。
- 单 Skill 专属配置默认放 `<source>/config/`；有已明确的项目级扩展用途时可放 `<project>/confs/<skill>.yaml`，不因假设扩展预建配置。
- 本次拆分的注册与部署信息使用 `config/workbench.yaml`；Public 只携带可忽略的 Host metadata，业务代码不得读取它或依赖全仓装配。

`config_sources` 是唯一显式、有序的 repo-relative YAML 清单；不扫描目录、不支持嵌套 include、不加载本机覆盖。
每个注册身份与每个配置字段只能定义一次；禁止重复 YAML key、symlink、路径逃逸和隐式后写覆盖。
`apps.workspace.config_store.load_skill_registry` 统一返回原 v4 有效视图及全部 source provenance，消费者不另行拼装。
共享数据坐标定义在 `shared_paths`，Skill 的 `data` 字段通过 `@shared:<key>` 引用；只解析坐标，不继承权限。
各 Skill 的 input/process/output、owner 与 project 限制保持独立；同目录不代表共同写域。
创建、移动、依赖变更和训练预检必须读取有效视图，但只写对应 physical owner 与必要清单，禁止把解析结果重新摊平到根文件。
配置变更进入 validation selector；迁移必须对比有效配置、Stage、路由与数据路径，并检查全部投影。

Project 可选声明三项路由字段：`visibility`、`routing.semantic=scoped|never`、
`invocation.explicit_user=allow|deny`，必须成组出现；hidden 必须 never/deny。
这只影响 Host 发现和路由，不改变 basic/stage/local 业务契约，也不产生执行授权。
Workbench Host 按当前 project 将生成索引中的 Project metadata 合并到 portable catalog，
过滤非当前项目、禁用、hidden 和不具备语义资格的 owner；portable discovery 本身不扫描项目。

`structure.dependencies` 只表达硬依赖。可选 `relationships[]` 分别标记
`handoff_to`、`consumes_contract`、`produces_contract` 与 `related`。
handoff 必须声明 `grant_policy=inherit_within_scope|explicit_user`，可声明触发 condition；
它是交接说明，不是自动执行、循环依赖或授权签发。产物关系使用 owner 已有的 contract id，
不复制 schema。Markdown 提及与否定边界不能推导成硬依赖。

## 准入和执行

Source 的业务语义由各 owner 持有；分类、前缀、依赖、mode、入口绑定由创建 owner 和 control-plane
validator 检查。CLI、router/API 及 owner 直接调用复用 `apps.agent.stage_entry`：先解析已登记的 Stage，
再进入已有 owner 的输入、scope、授权和写门禁，结果仍由 owner validator/readback 收口。
这个 gate 是守约执行的一致性边界，不是抵御同 UID 任意代码的 OS 隔离。

公共入口绑定读取下沉到平台 `apps.workspace.skill_stage_binding`，平台数据 owner 不反向 import agent。
完整 Stage schema/prompt 仍归 agent control plane 和各 Skill Source。schedule doctor 仅聚合 agent 的
Stage/profile 元数据解析与静态诊断；Lark Host adapter 仅聚合 `host_execution`，不重新实现 dispatcher。
这些精确跨域入口在 dependency validator 中登记，不开放任意跨 app import。

内部基础设施自己的 Stage 直接由确定性 handler 执行；sn-model/sn-subagent 不递归调用自己执行自己的 Stage。
sn-create-skill 可创建上述三类资产；用户级通用创建使用宿主原生 creator，本 Skill 不做公共发布。

## 执行面

Agent 执行结果只有 `executor=host|subagent|headless`。`host` 是当前 Agent，`subagent` 是实际原生子实例；
`headless` 是独立非交互调用，目前 `runner=sn_cli`。profile 属部署配置，不属于 executor 或 Stage。

原生执行面与 headless 不自动互相兜底；exec/req 不自动互换。仅 subagent 启动前不可用且隔离不是 required
时允许当前 Host 执行。启动后失败、超时和非法结果都停止本次 attempt，owner 按终态证据和副作用回读决定恢复。

无头调用唯一链路：owner CLI → 闭合 ModelExecutionRequest/v1 → Host helper → `.bin/agent_python sn-model`
→ 实际 profile kind 对应的 sn-cli exec/req → 真实执行 receipt → owner 校验和落盘。
模型正文不能生成或覆盖执行 receipt。receipt 不等于业务成功，也不赋予授权。Public 不探测或调用内部扩展。

## 改名、投影与历史

Source、活跃身份、命令和直接引用成组迁移；不保留双活 owner。改名不改变已有 knowledge/history/runs/outputs
数据落点，不批量改写历史文档、immutable receipt、digest 或 transcript。
历史身份先按原合同验证原始记录，再按兼容映射解释；旧 host_agent 记录不能仅换枚举就声称真实执行器已核实。

`control_plane.projections.retired_skills` 按名称退役宿主入口。保留 Source、注册、Stage、命令和历史记录；同步时撤掉 owned 链接，生成路由与候选时跳过该身份。恢复发布时移出清单，再运行 `make skill`。

Projection 仅由 owner 管理。先全 surface preflight，再修改确认为 owned 且 readback 匹配的链接；未知文件、
第三方资产、原生 creator 和 foreign manifest 不动。保留 `.wb-create-skill-projections.json` 与其中 owner 的
历史协议标识以验证既有 ownership，不把它解释为仍存在一个公共 creator。同步后 readback，第二次同步为 no-op。

周治理保持两个 job、一个 cycle 和 digest 门禁；`wb-weekly-governance` 是薄编排命令，不新增对应 Skill。
plist 只启动 owner CLI，不启动 TUI/durable Session。无模型 Stage 的 job 不声明模型二进制；独立业务工具依赖保留。

## 验收

注册/Source/Stage/入口一致；Public copy-outside-repo 且无内部扩展通过；非法绑定在副作用前失败；
headless 单次执行且 receipt 与 request/result digest 一致；owner 输出和历史读取兼容；selector、生成物、
投影 readback 通过。未运行的真实 runner、远端写入或业务任务不得声称已验证。
