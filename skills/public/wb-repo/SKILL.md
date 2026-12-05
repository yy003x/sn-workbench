---
name: wb-repo
description: "Read and analyze local repositories through bounded inspection, evidence-driven investigation of reviews/diagnoses/feedback, proactive health scans, and validated whole-repository understanding. Never implements fixes or owns Git, design, session operations, or finalization."
metadata:
  short-description: "仓库局部解释、证据调查、健康扫描与完整理解"
  category: public
---

# wb-repo Skill

## 概览

`wb-repo` 是可复制、可独立加载的仓库只读分析 skill。`wb-repo/` 目录包含业务运行所需的全部
instruction、prompt、reference、配置、脚本、`stages.yaml` 和测试；实现不得导入或读取该目录外的
Host 私有脚本、配置、schema、模板或命令入口。任何 Agent Host 都可以直接执行这些业务 contract；
Host 支持独立 Agent 时可以消费 execution hints 做增强，不支持时由当前 Agent 执行同一任务。

唯一环境前提是宿主提供文件读取能力和模型语义判断；直接使用脚本时需要 Python 3.10+，
`inspect.sh` 需要 Bash，Git 仓库身份采集会在系统存在 `git` 时启用。它们是运行环境能力，
不是仓库内文件依赖。没有 Git 时仍可使用文件系统 inventory，只是 branch/commit 留空。

## Owner 与边界

本 skill 回答“局部对象是什么、具体问题是否成立及为什么、全仓如何工作、当前整体是否健康”，
不修改目标仓库。

- 允许：只读目录与文件、Git 只读命令、现有日志和测试定义读取、prompt 渲染、evidence 校验。
- `health` 例外：仅在宿主结果通过 digest 和报告结构校验后，把报告原子写入目标仓库内。
- 禁止：源码或配置修改、测试/构建/格式化执行、安装依赖、Git 写入、部署和远端写入。
- 用户要求实现、设计、会话运维或 Git 交付时，交回 Host 切换相应 owner，不在本 skill 内执行。
  原请求已含后续实施时保留原授权连续 handoff，不要求用户生成另一份指令；没有 handoff 能力时明确说明。
- `documents/designs/**` 是历史证据：允许 list/read/inspect/doctor，但不得恢复 retired workflow、
  修改历史 metadata，或把历史 contract 当成新的 planning owner。

## 文件布局

```text
wb-repo/
├── SKILL.md
├── agents/openai.yaml
├── stages.yaml                    # owner-local portable Stage contract
├── config/understand.json
├── prompts/*.md                   # workflow 映射见 references/workflows.md
├── references/*.md
├── scripts/
│   ├── inspect.sh
│   ├── repo.py
│   ├── health.py
│   ├── understand.py
│   ├── model_stage.py
│   └── runtime.py
└── tests/*.py
```

所有路径都从 `SKILL.md` 所在目录解析，不能假设 skill 位于某个固定仓库层级。

## Capability 与 Stage

Stage 是具有稳定 Input、Output、Context、Validation 和 Retry Boundary 的任务单元，不等于 prompt、
model、agent 或执行位置。Capability 可以由一个或多个 Stage 组成：

| Capability / mode | 正式 Stage | Input / Context | Output / Validation |
| --- | --- | --- | --- |
| `inspect`: summary、explain-code、read-doc、test-cmd、docs、ask | `wb-repo.inspect` | bounded、shallow、当前主线程 | 局部结论；不构建全仓 evidence、不做独立复核 |
| `investigate`: review、diagnose、feedback | `wb-repo.investigate` | 具体 change、symptom 或 claim；repo discovery | `InvestigationResult/v1`；digest、mode、evidence path 和 schema 校验 |
| `health` | `wb-repo.health_scan` | proactive、repo-wide snapshot | 固定章节健康报告；校验后由 owner 原子写入 |
| `understand`: evidence | `wb-repo.understand_evidence` | repository discovery；可由 wrapper 分片/并行 | 严格 Repository Evidence Model JSON |
| `understand`: report | `wb-repo.understand_report` | 仅 validated evidence 的 closed payload | 固定章节 Markdown 与 evidence 引用校验 |

路由问题只有四类：

- `inspect`：What is this? 局部、快速、低成本读取。
- `investigate`：Is something wrong? Why? Is this feedback valid?
- `understand`：How does this repository work as a whole?
- `health_scan`：What is currently unhealthy or risky across the repository?

`inspect` 不得承担具体 bug 根因、完整 review、feedback 核验、系统性风险或完整架构理解。

`SubagentRequest/v2` 是 self-contained provider-neutral JSON，携带闭合业务 prompt、owner-local
delegation semantics、portable execution hints、effects、completion 与绑定语义载荷的
`content_digest`，但不携带 provider/model/profile/effort。`source` 只用于 identity，不用于 policy
lookup。`isolation=preferred` 允许 Host 在没有独立 Agent 能力时由当前 Agent 直接执行；只有明确的
`execution_requirements.isolation=required` 才能因为隔离能力缺失而阻断。
Stage 名不编码当前 agent 数量或拓扑；将来 investigate 改为并行 investigator + verifier 时，业务
Stage 和 `InvestigationResult/v1` 保持不变。

兼容入口只接受旧 `wb-repo.review`、`wb-repo.diagnosis` 并分别规范化为
`wb-repo.investigate mode=review|diagnose`；它们是 deprecated alias，不进入 registry，也不执行
两套逻辑。`feedback` 从未是独立 Stage，始终使用 `mode=feedback`。

## 信息充分性与可见交互

触发后先用 1–2 句提示正在使用 `wb-repo`、调查对象、只读范围和将核对的证据，不输出完整计划。
主动判断当前分析/诊断目标的信息是否足够，先读取可自行取得的代码、配置、日志和测试定义。
只有无法自行取得且会实质改变目标、范围或结论的缺口才问用户：每轮提 3 个问题；不足 3 个真实
缺口只问剩余项，不凑数。每题独立编号，说明影响和推荐；回答后保留已确认内容并重检，部分回答
不算全部闭合，持续追问直到当前目标的信息足够。无法由用户补齐的证据限制应报告，不循环盘问。

阶段变化和结果回复简短说明已检查什么、直接证据、当前充分性、剩余盲区和下一步。诊断已涉及修复时
区分“根因证据是否充分”“修复范围/验收是否明确”“是否有实施授权和环境限制”，但不因一句“准备好”
伪造 confirmed 或验收通过，也不把纯原理问答扩大成实施准备。只要求分析时保持只读；回答问题和
只读“继续”不产生写授权。已授权“分析后修复”时，由 Host 在当前 owner 完成后交给实施 owner。

提示属于外层用户会话：严格 JSON Stage 不加前言或新增字段，调查缺口放入既有 `open_questions`，
Host 从中按每轮 3 个组织追问并保留剩余项。用户要求完整报告时仍交付报告；默认不重复展示长计划。

## 工作流

1. `resolve`：确认目标仓库、模式、范围和输出深度。
2. `prepare`：只读采集目标范围内的源码、文档、diff、日志、manifest 和测试定义。
3. `produce`：inspect 由当前宿主在 bounded scope 内判断；其它 Stage 可直接执行，也可生成闭合
   request 交给 Host extension，随后消费 digest-bound 结果。investigate 额外校验统一 JSON contract。
4. `validate`：核对路径、repository identity、schema、章节、反证和证据覆盖。
5. `result`：先给结论和关键证据，再给剩余盲区与唯一下一类 owner。

诊断结论使用 `confirmed | likely | possible | blocked`；只有回读到直接仓库证据才可标记
`confirmed`。模型候选本身最多是 `possible`。

## 目录内入口

在任意位置用 skill 目录绝对路径调用：

```bash
bash <wb-repo-dir>/scripts/inspect.sh --repo <repo> --list
bash <wb-repo-dir>/scripts/inspect.sh --repo <repo> --print-prompt summary "<task>"
bash <wb-repo-dir>/scripts/inspect.sh --repo <repo> review "<scope>"
bash <wb-repo-dir>/scripts/inspect.sh --repo <repo> diagnose "<symptom>"
bash <wb-repo-dir>/scripts/inspect.sh --repo <repo> feedback "<claim>"
python3 <wb-repo-dir>/scripts/understand.py --print-config
python3 <wb-repo-dir>/scripts/repo.py health --repo <repo> --dry-run --json
python3 <wb-repo-dir>/scripts/repo.py health --repo <repo> --json
```

缺少 Stage 结果时，入口返回 `status=execution_required` 和 `execution_request`，退出码为 `3`。
Host 明确选择 `--host-executor host|subagent|headless` 记录实际执行面；headless 还须提供
`--host-receipt-file`（health）记录真实 runner/profile 和 request/result digest。Public 不解析部署 profile，
也不自行启动模型扩展。随后以相同 request 的
`content_digest` 和结果文件继续。结果校验失败不得写报告或进入下一阶段。完整参数和输出见
`references/workflows.md` 与 `references/health.md`。

## 输出

- `inspect`：结论优先，只列支撑局部问题的关键路径；不得声称 repo-wide 完整性。
- `investigate`：统一 `InvestigationResult/v1`；review 给 severity，diagnose 可给 root cause/causal
  chain，feedback 给 verdict，三者共享 evidence、counter-evidence、confidence 和 validation。
- `understand`：用户明确要求完整仓库理解时才展开完整报告；evidence 不落盘。
- `health`：默认写入 `<target-repo>/outputs/wb-repo/health/<timestamp>-health.md`；当前回复只需状态、最高风险和路径。

## 引用路由

- 完整 workflow、investigation contract 和 host continuation：`references/workflows.md`。
- health 写入协议：`references/health.md`；业务 prompt：`references/health-prompt.md`。
- 自然语言 Stage 选择：`references/stage-routing-guide.md`。
- diagnose 的假设竞争、因果证据与结论门禁：`references/causal-evidence-gates.md`。

这些引用全部位于当前 skill 目录，按 `SKILL.md` 的相对路径读取。

## 安全边界

- prompt 明确声明 `side_effects: read_only`；宿主不能因模型建议扩大权限。
- inventory 排除生成目录、常见 secret 文件和真实 `.env`；输出仍采用最小披露。
- 结果必须匹配当前 request digest；executor 记录实际的 host、subagent 或 headless，不把无头调用伪装成原生执行。
- investigation 结果必须通过 mode、固定字段、枚举、confidence 和 repo-relative evidence path 校验。
- evidence 必须通过 schema、路径存在性、Git identity 和覆盖检查；report 不能引用 evidence 外路径。
- 任何依赖缺失、digest 不匹配、结构不完整或证据漂移都返回失败，不伪造完成。

## 验证

以下验证只依赖本目录及系统 Python/Bash：

```bash
bash -n <wb-repo-dir>/scripts/inspect.sh
python3 -m py_compile <wb-repo-dir>/scripts/*.py
PYTHONPATH='' python3 -m unittest discover -s <wb-repo-dir>/tests -p 'test_*.py'
```

测试会把整个 skill 复制到临时目录，清空 `PYTHONPATH`，再从原 repository 外部运行入口；这是一条
强制的去依赖回归门禁。

## 脚本依赖

- Skill-local：`config/`、`prompts/`、`references/`、`scripts/`、`tests/`。
- 仓库内 shared scripts/config/templates/schema：无。
- Cross-skill runtime：无硬依赖；Host 可选使用原生隔离 Agent 优化执行，但不改变本 Skill contract。
- 系统能力：Python 3.10+；Bash 仅用于 `inspect.sh`；Git 可选。
- 宿主能力：读取目标仓库、按当前 execution policy 启动 native subagent、返回结果。

## 完成标准

结果清楚区分事实、推断和缺失证据；所有关键判断可回到目标仓库路径或命令结果；没有越过只读
边界；需要其它工作时给出明确 handoff 类型，Host 只在原授权覆盖时继续。完整仓库报告还必须覆盖主要功能与实现文件、服务、
调用链、使用方式、实现边界以及未确认项。
