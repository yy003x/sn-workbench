# Workspace Governance

本应用负责 Workbench project scope、数据 owner、路径配置中心和目录创建入口。项目事实写入对应项目目录，活动运行态写 `runs/<project|global>/`。

配置目录由 `apps/workspace/conf/environment.yaml`、根 `.env.example` 和 `configs/README.md` 定义。只读体检入口：

```bash
.bin/agent_python config-doctor --json
```

需要按模板分组整理本机根 `.env` 时先 dry-run，再显式写入：

```bash
.bin/agent_python config-doctor --normalize --json
.bin/agent_python config-doctor --normalize --apply --json
```

整理过程只补齐缺失字段并保留已有值；输出只包含字段数量和错误路径，不输出真实值。

稳定入口：

```bash
.bin/agent_python fact-owner doctor --json
.bin/agent_python -m apps.workspace.write_policy doctor --json
.bin/agent_python workspace-path doctor --json
.bin/agent_python workspace-path resolve --owner knowledge --project global --leaf processed --json
.bin/agent_python workspace-path resolve --owner knowledge --project global --leaf index --json
.bin/agent_python sn-lifecycle scan --json
.bin/agent_python sn-lifecycle status --json
.bin/agent_python wb-weekly-governance status --json
```

`write_policy` 是现有调用方的兼容解析入口，实际只读取
`configs/skills.yaml#skills.<id>.data`，把 `input` 映射为旧 `read_path`，
把 `process + output` 映射为旧 `write_path`。

`fact-owner` 从 `configs/skills.yaml` 的 `owner + data.process/output` 动态推导
数据 owner，不再维护重复路径树；manager 的固定入口、实现归属和默认项目读取
`apps/workspace/conf/managers.yaml`。

`workspace-path` 负责路径配置聚合和目录创建 API：路径策略和 lint policy 分别位于 `apps/workspace/conf/workspace.yaml#paths` 与 `apps/workspace/conf/workspace.yaml#lint`。业务代码不得直接读取 YAML 拼路径，必须调用 `apps.workspace.workspace_paths.resolve_workspace_dir()` / `ensure_workspace_dir()`，或从脚本侧调用 `apps/workspace/cmd/workspace-path resolve --ensure`。

路径配置中心只保存逻辑 bucket 和 owner 默认策略，不替代已有事实源：

- 根目录、domain app 和 app 壳仍由 `apps/workspace/conf/workspace.yaml` 管。
- 项目注册仍由 `configs/projects/<project>.yaml` 管，project id 与同名目录统一。
- 项目 bucket 仍由 `configs/projects/<project>.yaml` 管。
- 声明 `data` 的 skill，其 owner、项目范围和稳定输入/过程/输出根由 `configs/skills.yaml` 管。
- manager registry 和 project 默认解析由 `apps/workspace/conf/managers.yaml` 管。
- secret 和本机覆盖只放 `.env` 或未入库 local 配置，不进入 workspace conf。

`configs/skills.yaml` 登记全部 skill；目录契约对 `data` 字段采用 opt-in。
`wb-work` 等未声明 `data` 的通用执行 skill 仍可启用，但不受目录约束。

manager 可选声明 `default_project_id`，作为该 owner 的首要默认事实源：解析顺序是显式 `--project`、manager 默认项目、cwd/input path、producer/context（如进程 `WB_PROJECT`）、根 `.env` 的 `WB_PROJECT`。各 manager 的默认项目见 `apps/workspace/conf/managers.yaml`。

新增共享实现必须放入 `apps/workspace/fact_owner.py`、`apps/workspace/project_scope.py`、`apps/workspace/workspace_paths.py` 或对应 `apps/<id>/*.py` 模块。生产代码里的目录创建默认会被 `workspace-path lint` 拦截，除非它属于 workspace API、atomic writer、skill 源资产创建或当前 policy 明确登记的直接 writer。

`sn-lifecycle` 是 Repo 瘦身 owner：人工 domain enabled/cooldown policy
读取 `configs/lifecycle.yaml`，固定 source/action adapter 与安全协议读取
`apps/workspace/conf/lifecycle.yaml`。Scheduled run 首次只建立 baseline，
后续可执行经 owner gate 允许的 archive/quarantine，但永不物理删除
quarantine；cleanup 与 restore 都要求显式精确参数。普通 outputs、runs、
history、knowledge、cache、`.venv` 和 build/dependency 产物只生成聚合
inventory 与 owner handoff。

`wb-weekly-governance` 是周治理的单一调度入口。周六 `repo-data` 调用
`wb-repo` 与 `sn-lifecycle`，生成带 digest 的同周期 evidence bundle；周日
`learning` 必须先验证该 bundle，再由 `sn-finalize` 归一化 Session 历史、
`sn-memory` 写入脱敏摘要索引、`sn-learning` 形成候选、`sn-training` 做确定性
回归评估，并由 `sn-rules`、`sn-create-skill`、`sn-memory`、`wb-work` 或
`sn-knowledge` 执行通过训练门禁的目标修改。原始 transcript 不进入 TaskRecord、memory 或 candidate。
