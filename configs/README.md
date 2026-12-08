# Workbench 配置契约

`configs/` 只保存人会阅读、会调整、并会影响使用体验的 YAML。机器协议和固定运行数据放到所属 App 的 `conf/`。

## 三类配置

| 类型 | 位置 | Git | 内容 |
| --- | --- | --- | --- |
| 共享配置 | `configs/<owner>.yaml` | 跟踪 | 日常运行参数和跨项目默认值 |
| 项目配置 | `configs/projects/<project>.yaml` | 跟踪 | 项目名称、领域和真正存在的项目差异 |
| 本机覆盖 | `configs/local/<owner>.yaml` | 忽略 | 模型档位、设备能力、本机目标等机器差异 |

Secret 只写根 `.env` 或外部 secret store，不写任何 YAML。`~/.sn/configs/` 属于外部 Runtime，不属于本仓配置。

## 机器配置与数据

`apps/<owner>/conf/` 保存 schema、manifest、模板、词表、catalog 和固定机器规则。它们通常不需要日常修改，也没有本机覆盖层。

当前机器配置入口：

| 文件 | 用途 |
| --- | --- |
| `apps/workspace/conf/environment.yaml` | 环境变量目录 |
| `apps/workspace/conf/workspace.yaml` | 根布局、路径 bucket 和 lint 规则 |
| `apps/workspace/conf/managers.yaml` | manager 入口、实现 owner 和默认项目等固定机器数据 |
| `apps/workspace/conf/lifecycle.yaml` | Repo 瘦身的固定 domain adapter、安全排除和归档协议 |
| `apps/agent/conf/runtime.yaml` | sn-cli Runtime 兼容契约 |
| `apps/agent/conf/skill-routing.yaml` | 从 `configs/skills.yaml` 生成的 Routing compatibility view，不人工修改 |
| `apps/agent/conf/validation-selection.yaml` | task-owned 文件到固定验证 check 的机器选择契约 |

机器协议需要演进时可以使用 `schema_version`；人工 YAML 默认禁止该字段，唯一例外是作为 Skill control plane 的 `configs/skills.yaml`。

## 人读配置

| 文件 | 用途 |
| --- | --- |
| `content.yaml` | 内容图片质量 |
| `lifecycle.yaml` | repo 级自我清理的数据域开关和统一冷却周期；固定 action、source、archive 与删除门禁在机器配置 |
| `knowledge.yaml` | Knowledge 处理、检索、索引和 source |
| `knowledge-models.yaml` | Knowledge 当前档位与完整模型表 |
| `learning.yaml` | sn-learning 的 repo 级学习源开关、复盘窗口、信号阈值和单次候选上限；不加载本机覆盖 |
| `runtime-conversation.yaml` | Runtime 对话额外允许的本机工作区根；绝对路径只写 local overlay |
| `schedule.yaml` | Scheduler 总开关、启用项目集合，以及全部定时任务的单项启用；机器 crontab、action 与 sources 位于 task bindings |
| `skills.yaml` | 人工 Skill registration control plane：Public Host HOME 环境变量映射、结构 Scope/dependency、taxonomy、visibility、routing、invocation、业务 scope、project/data contract；不保存业务 Stage/executor/profile |
| `projects/*.yaml` | 项目名称、领域和项目专属功能差异 |

## 注释协议

Tracked 的人读 YAML 第一条非空行必须是 `# 用途：...`。每份配置在用途说明后，按实际情况补充以下注释：

```yaml
# 用途：这份配置影响什么使用体验或运行行为。
# 本机覆盖：configs/local/<owner>.yaml；没有本机层则写“无”。
# 可选值：列出受限枚举、数值范围或说明“自由文本/已登记 id”。
```

- 枚举、范围或特殊默认值紧挨对应 section 写注释，例如 `0` 的含义、空对象继承什么、`true/false` 分别控制什么。
- 无受限可选值时可以省略“可选值”行；不写猜测的枚举，必须以 loader、schema 或实际 consumer 为准。
- 注释是 YAML 注释，不是新的配置字段；不要使用 `description`、`note` 等只为解释而不会被 consumer 读取的键。
- 发现固定 schema、词表、catalog、模板、机器协议或不可由人日常调整的数据，应迁到 `apps/<owner>/conf/`，并更新唯一 loader；不要把机器数据伪装成 `configs/` 参数。

## 加载规则

常规优先级：

```text
共享 YAML < 项目差异 < 本机 YAML < process env < CLI
```

owner 只加载实际需要的层，不为形式完整创建空文件。`<project>` 同时表示 project id 和仓库根下的同名项目目录；项目 YAML 不允许另配 `root`。只有真实差异才配置 `paths` 或 `knowledge_references`。

`skills.yaml` 是 Workbench Skill 全局 control plane 的唯一显式装配清单，字段由各 owner 配置持有。
`apps.workspace.config_store.load_skill_registry` 统一组装并返回原 v4 有效视图及全部 sources；
不叠加 `configs/local/skills.yaml`。所有 source skill 都必须登记；只有带
`data` 的 skill 进入标准化数据目录契约。`data` 只配置 `sources`、`input`、
`process`、`output` 根，skill 内部逻辑子目录自行处理。
`control_plane.projections.home_envs` 是 Public Host HOME 环境变量名的唯一数组；投影创建、更新、
检查、清理和 rollback 共用该数组。变量不存在或为空时跳过对应 Host，数组为空时不执行任何用户级
Host 投影。`configs/wb-projections.yaml` 的 `retired_skills` 按登记名称控制宿主发布状态，投影、会话路由与语义目录共用此清单。登记、Source 和后台命令保留。
Public Skill 需要保留本仓 project/data 落点时，使用外部
`bindings.workbench.{projects,data}`；该窄 binding 只由本仓 adapter 合并消费，不能被 Public Source
当作正确执行的依赖，也不能与顶层同名字段并存。
`structure.scope/project/dependencies` 是 Source、Host Projection 与依赖边界的结构事实；
`taxonomy/visibility/routing/invocation/ownership/scope/permissions` 是路由和业务
契约分类的 control-plane metadata；其中 routing/scope 已参与机器过滤，但 permissions、
visibility 与 explicit invocation 不构成完整 ACL。真实执行授权仍由 interaction mode、
execution grant、owner contract、data/write policy 和各 manager machine gate 决定。

业务 Stage 的唯一事实源位于所属 Skill Source 的 `stages.yaml`：Public 使用
`skills/public/<skill>/stages.yaml`，Workbench 使用 `skills/internal/<skill>/stages.yaml`，Project 沿用
`<project>/skills/<skill>/stages.yaml`。schema 为
`portable-skill-stages/v1`。它只描述 description、effects、delegation、optional execution hints、
completion 和 retry；不得包含 executor/provider/model/profile/tool/reasoning_effort/transport。
Host 可以忽略 hints 并直接执行，只要满足 business contract。Workbench 的可选执行扩展分别在
`skills/internal/sn-subagent/config/hosts.yaml` 与 `skills/internal/sn-model/config/{profiles,overrides}.yaml` 管理部署
差异；删除这些扩展或 overrides 后 Public Skill 仍必须可用。

Public Skill 的目录本身必须是完整发布单元，不得引用 Workbench/Project 私有实现、配置或 Runtime；
`sn-create-skill` 的 portability gate 与 extension-free 测试负责验证这一边界。`wb-*` 均以 Public
Source 发布；其 hidden/developer、semantic never/gated、project/data 等 Workbench 部署差异仍由
control plane 和 `bindings.workbench` 表达，不反向成为 Public Source 的运行前提。

`learning.yaml#sources` 只控制 repo 级学习扫描面。TaskRecord/resolution 是
自动 candidate 的唯一 canonical anchor；contract、rules、skills、configs、
登记 outputs、scheduler、validation、lifecycle report、insight、memory 和
knowledge metadata 只形成 metadata/usage observation，不能绕过确认门禁。

`lifecycle.yaml` 只保留 `eligibility.cooldown_cycles` 与
`domains.<id>.enabled`。项目登记、source adapter、action、archive 格式、
quarantine 和物理删除确认属于 `apps/workspace/conf/lifecycle.yaml`
固定机器协议，不允许在人读配置中覆盖。非 archive 域只持久化 aggregate
inventory，单 partition 枚举上限由机器安全协议固定为 250,000，避免
`.cache`、`.venv`、outputs 和 knowledge 盘点反向制造存量。

本机覆盖与共享配置同名，例如：

```yaml
# configs/local/knowledge-models.yaml
profile: high
```

## 新增配置

### Skill 配置的使用范围

| 范围 | 唯一落位 |
| --- | --- |
| 跨项目或跨类别 | `configs/`；全仓路由、配置清单仍是 `skills.yaml` |
| 两个以上内部 Skill | `configs/sn-<domain>.yaml`，例如 `sn-learning-pipeline.yaml` |
| 两个以上 Public Skill 的 Host 配置 | `configs/wb-<domain>.yaml`，例如 `wb-projections.yaml` |
| 同一项目多个 Skill | `<project>/confs/<domain>.yaml` |
| 单 Skill | 默认 `<source>/config/workbench.yaml`；已明确项目扩展用途时可使用 `<project>/confs/<skill>.yaml` |

此规则用于 Skill 注册/数据配置；既有其它 app 配置、项目身份配置、本机层与固定机器资产未在本次迁移中搬动。
每个分片由 `config_sources` 显式登记，不做目录扫描或递归 include。禁止重复身份、重复字段、路径逃逸和 symlink。
`shared_paths` 仅抽取数据坐标；`data` 中以 `@shared:<key>` 引用，输入、输出与写权限仍分别归每个 Skill。
物理配置格式见 `apps/workspace/conf/skill-config-source.schema.json`，组装后的格式仍为
`apps/agent/conf/schemas/skills-control-plane.schema.json`。文中 `skills.yaml#skills.*` 表示组装后的逻辑视图，
修改必须定位到实际 owner 文件，不把完整视图写回根清单。Public Source 不消费 Workbench 部署配置。

新增前必须回答：

1. 人是否会日常修改？会则放 `configs/`，否则放所属 `apps/<owner>/conf/`。
2. 是否只在单个项目不同？是则写项目 YAML，否则写 owner YAML。
3. 是否只在本机不同？是则写 `configs/local/`；Secret 改写 `.env`。
4. 谁读取、如何叠加、如何验证？必须有唯一 loader 和 source 展示。

禁止为了减少文件数合并无关 owner；也禁止为预留能力创建空配置。

## 验证

```bash
.bin/agent_python config-doctor --json
.bin/agent_python -m apps.workspace.cli.validate_root_layout
bash scripts/validate.sh --quick
```
