# Workbench Skill Scope 与多 Host Projection Contract

状态：Active  
Owner：`wb-create-skill`  
Registry：`configs/skills.yaml`  
Generated inventory：`skills/index.json`

## 1. 不变量

1. Every Skill has exactly one Scope.
2. Dependencies flow outward only.
3. Public Skills are completely self-contained.
4. Projects are isolated from each other.
5. Skill Source is authoritative; Projection is derived.
6. `.agents/skills` must never become a Skill Source.
7. `wb-create-skill` owns Skill Scope、structure、dependency validation 与 Projection lifecycle。
8. Scope move 只改变 Source/Projection 结构；业务 Stage、routing eligibility、授权和 completion 仍由
   各自 owner 与 control plane 明确声明。
9. `wb-*` 使用 Public Source 不等于全部进入语义路由；hidden/internal adapter 仍可保持显式或内部调用。

## 2. Scope 与 Source

Scope 从小到大：

```text
Project -> Workbench -> Public
```

| Scope | 权威 Source | 可依赖 |
|---|---|---|
| Public | `public/<skill>/` | Public |
| Workbench | `workbench/<skill>/` | Workbench、Public |
| Project | `skills/<project>/<skill>/` | Same Project、Workbench、Public |

禁止 Public 反向依赖 Workbench/Project、Workbench 依赖 Project、Project A 依赖 Project B。

结构身份只在现有 registry 中扩展，不建立第二套人工事实源：

```yaml
skills:
  example:
    enabled: true
    structure:
      scope: public
      dependencies: []
```

Project Skill 额外声明唯一 `structure.project`，并与现有 `projects: [<project>]` 及 Source 路径一致。
原 `scope.kind` 继续表达业务路由/对象可用范围，与 `structure.scope` 不互相覆盖。

Public Skill 如需保留只供 Workbench adapter 消费的宿主绑定，只能在 registry 声明：

```yaml
bindings:
  workbench:
    projects: [<project>]
    data: { ... }
```

`bindings.workbench` 只允许 Public Skill 使用，子字段仅允许 `projects`、`data`，并分别与同名顶层
字段互斥；Public Skill 继续禁止顶层 `projects`、`data`。该 binding 属于 Workbench control-plane
adapter metadata，Public Source、其自有测试及 copy-outside-repo 发布单元都不得消费。Scope 从
Workbench 移到 Public 时，`move` 在一个 candidate 中把现有顶层 `projects`/`data` 原子迁入该
binding；反向移动在无冲突时原子还原，dry-run 也必须验证转换后的 candidate。

## 3. Public 发布单元

一个 `public/<skill>/` 目录包含其正确执行所需的自有 prompt、script、schema、reference、asset、test
和 implementation。可依赖宿主原生能力、OS/runtime、显式外部 dependency 或声明过的其它 Public
Skill，但不能依赖：

- `workbench/` 或任何 Project Source；
- `apps/`、`configs/`、`rules/`、`WB_ROOT` 等 Workbench 私有实现；
- 逃逸自身目录的相对路径或 symlink；
- 本仓 cwd、Project 存在性或 Workbench 私有 Skill 安装状态。

`skill-governance validate` 对这些明显越界做静态 portability gate；发布方仍需运行 Skill 自有 test。

## 4. 多 Host Projection

```text
public/<skill> + configs/skills.yaml#control_plane.projections.home_envs[]
                                    -> ${<environment>}/skills/<skill>
workbench/<skill>                  -> .agents/skills/<skill>
skills/<project>/<skill>           -> <project>/.agents/skills/<skill>
```

`configs/skills.yaml#control_plane.projections.home_envs` 是 Public Host HOME 环境变量名的唯一数组。
sync 的创建/更新、check、inspect、doctor、clean 和 rollback 都通过同一 loader 解析；不得在代码、
Makefile 或另一份 runtime 配置重建变量表。每个非空环境变量值必须是无 glob 的绝对 Host home，实际
surface 统一追加 `skills/`。变量不存在或为空时跳过，不扫描用户目录，也不回退 `~/.agents`、
`~/.claude`、`~/.codex` 或 `~/.grok`；数组为空时没有用户级 Public surface，sync 与 clean 均为零
动作。多个变量若解析到同一 surface，写入前以 owner 冲突失败。

`~/.agents/skills` 的兼容能力保留为显式 surface：

```bash
.bin/agent_python skill-governance sync --surface agents="$HOME/.agents/skills"
```

`make skill` 不传这个 surface，因此默认不会创建、刷新或清理它。`~/.claude/skills` 同样不是硬编码
fallback；只有 `CLAUDE_CONFIG_DIR` 被明确设置为 `~/.claude` 时才会成为 active surface。未激活的
既有目录与 ownership manifest 均保持不变。其它 Host/profile 也可显式传入
`--surface <host>=<absolute-skills-directory>`，且同一 Host id 只能映射一个绝对目录。Workbench 与
Project 仍只投影到各自 `.agents/skills`；Project Projection 只含当前 Project Source，不能包含其它
Project Skill。

Projection 是 symlink Discovery View：

- 不保存独立实现；
- 不人工维护；
- Source 变化后可重建；
- Source 删除/移动后 stale owned link 可同步清理；
- 每个 surface 对同一 Source 至多有一个确定 target；Public Source 可在多个显式 Host surface 各有一个 target。

## 5. Ownership manifest 与冲突规则

每个 surface 在自身 skills 目录的 `.wb-create-skill-projections.json` 保存 schema v2 ownership
manifest：owner、精确 `host/scope/project/target_root`，以及每个 Skill 的绝对 `source`、
`source_digest`、绝对 `target`。它不是第二份 Skill registry，只界定哪些 symlink 可由同步器修改。

同步器只处理 manifest 登记项。目标同名未知文件/链接返回 `conflict`；用户第三方文件、foreign
manifest、`mozi` 等未登记资产，或已被外部替换的 owned path 均不覆盖、不采用、不删除。Source
迁移修复及 stale 清理还要求实际 symlink target 与 manifest 记录的旧 Source 一致。

任何写入前都必须完成全 surface preflight，并冻结每个 link 与 manifest 的 before/after state；任一
surface 有 `conflict`/`invalid` 时零写入。apply 中失败则按已应用 plan 自动回滚。`sync`、`check`、
`doctor`、`clean` 均返回确定性 `WB_SKILL_PROJECTION_RECEIPT_V1` receipt；已实际应用的 `sync`/
`clean` receipt 可供显式 `rollback` 使用。rollback 先校验 receipt digest、允许的精确 surface 与所有
after state，再以全 surface preflight 原子恢复；外部状态已变化时 fail closed。

状态：`ready`、`missing`、`stale`、`dangling`、`wrong_target`、`conflict`、`invalid`。

## 6. 治理命令

```bash
.bin/agent_python skill-governance create ...
.bin/agent_python skill-governance inspect [--skill <name>] --json
.bin/agent_python skill-governance validate --json
.bin/agent_python skill-governance sync [--dry-run|--check] [--surface host=/abs/path] --json
.bin/agent_python skill-governance clean [--dry-run|--check] [--surface host=/abs/path] --json
.bin/agent_python skill-governance doctor [--surface host=/abs/path] --json
.bin/agent_python skill-governance rollback --receipt <receipt.json> [--surface host=/abs/path] --allow-write --json
.bin/agent_python skill-governance move --skill <name> --scope <scope> [--project <id>] --allow-write
.bin/agent_python skill-governance set-dependencies --skill <name> [--dependency <name>]... --allow-write
```

`create` 根据 Scope 选择 Source；`move` 一致迁移 Source/registry/旧新 Projection；
`set-dependencies` 原子替换依赖声明并验证全图；`validate` 检查
Source/metadata/Scope/dependency/portability；`sync` 幂等维护 owned symlink；`inspect` 与 `doctor`
提供单 Skill 和 Workspace readback。

`clean` 只删除调用时由同一 Host 配置激活或显式追加的 Public surface 中 manifest 登记且 target receipt
一致的 symlink，并移除对应 manifest；不清理未激活目录、Workbench/Project surface，也不触碰未知
用户资产。
业务 Skill 不检测 extension 或自行管理 Projection。

## 7. 完成信号

- control plane v4 合法，目录、registry、frontmatter 一致；
- `skills/index.json` schema v3 最新，并暴露 name/scope/project/source/projection/dependencies；
- Scope dependency 与 Public portability tests 通过；
- 所有 enabled Skill 在当次 env/CLI 激活 surface 的 owned Projection 为 `ready`；
- sync 第二次执行 `changed=0`；
- 每个精确 surface 只有自身 manifest 声明的 owned Projection，foreign/未登记资产不变；
- sync/check/doctor/clean/rollback receipt 可验证，失败 apply 与显式 rollback 均恢复全 surface before state；
- 既有 Skill/Stage/routing/execution/control-plane regression 通过。
