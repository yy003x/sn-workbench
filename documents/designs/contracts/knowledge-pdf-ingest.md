---
design_id: knowledge-pdf-ingest
design_type: feature-design
scope: repo
project_id: shuheng
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---


# Knowledge PDF 图文入库设计方案

## 结论

为 `wb-knowledge` 增加 PDF prepared ingest 流程：核心实现位于 `apps/knowledge/`，入口为 `.bin/agent_python kb-runtime` 命令 id，`workbench/wb-knowledge/SKILL.md` 承载操作流程和写入门禁。第一阶段支持 PDF 文本抽取、图片本地化、Markdown 相对引用、图片 OCR、规则标签和 FTS 检索；vision caption 作为后续扩展，默认关闭，不阻塞基础入库。

设计深度：standard

设计路径：`documents/designs/pending/knowledge-pdf-ingest.md`

## Proposed Plan

- 推荐路径：新增 `wb/knowledge/pdf_ingest.py` 作为 PDF 图文 source package 生成器，复用现有 `process` / `ingest` / `index` 链路完成入库。
- 本轮建议执行范围：先实现 `shuheng` 项目 PDF 图文入库的 P0/P1 能力，不引入默认 vision 模型推理。
- 阶段顺序：P0 设计与命令骨架 -> P1 PDF prepared package + 图片 OCR/tag + FTS 检索 -> P2 doctor/依赖诊断和索引健康修复 -> P3 vision caption 可选扩展。
- 自动执行边界：本地文件写入必须显式 `--project shuheng` 和 `--allow-write`；默认不执行远端写入、不启动后台任务、不重建全量 vector。
- 必须再次确认的动作：删除或覆盖既有 KB 数据、启用 vision caption、全量 vector rebuild、安装大模型或后台下载模型。
- 暂不做事项：不新增 `pdf-knowledge` skill；不把核心实现放进 `apps/`；不复制一套独立 KB；不默认启用 Qwen-VL；不自动提交或 push。
- Minimality Check：现有 `wb-knowledge` 是唯一 KB skill，PDF 图文入库属于 KB prepared ingest 的缺口，应增强 `wb/knowledge` 而不是新增 app/skill。
- 验证摘要：用 `/Users/yang/Downloads/⭐️0709秒杀SOP_优化版.pdf` 和 `/Users/yang/Downloads/7.9周公众号活动节奏.pdf` 做 smoke，验证 Markdown、assets、processed JSON、FTS 搜索和 source readback。
- 回滚摘要：代码回滚为删除新增 `pdf_ingest.py` 和 CLI/config/docs 改动；运行产物可按 batch 删除 `<project>/knowledge/inbox/<batch>/`、`runs/<project>/knowledge/processed|manifests/<date>/` 并重建索引。
- 用户确认状态：confirmed for design；implementation 仍需用户明确执行。

## 任务实现地图

- 要完成的事：把 PDF 解析为可入库 source package，包含 Markdown 正文、本地图片、图片 OCR/标签、manifest 和 processed JSON，使文本和图片都可被 `wb-knowledge` 检索。
- 不做的事：不启用默认 vision caption；不做远端写入；不做后台服务；不做全量删除；不把 outputs 或 runs 当长期事实源。
- 当前事实源：`apps/knowledge/README.md`、`configs/knowledge-models.yaml`、`configs/skills.yaml#skills.wb-knowledge`、`wb/knowledge/{config,cli,processing,indexing,searching,vectoring}.py`、`workbench/wb-knowledge/SKILL.md`、`configs/projects/shuheng.yaml`。
- 预计执行步骤：新增 PDF package 生成器 -> 增加 CLI 子命令 -> 补配置和文档 -> 用两个 PDF 做 smoke -> 跑索引和搜索抽检 -> 运行 repo 验证。
- 预计修改目录/文件：`wb/knowledge/pdf_ingest.py`、`wb/knowledge/cli.py`、`wb/knowledge/processing.py`、`wb/knowledge/doctoring.py`、`wb/knowledge/config.py`、`configs/knowledge-models.yaml`、`apps/knowledge/README.md`、`workbench/wb-knowledge/SKILL.md`、相关测试或 fixture。
- 预计同步的数据：`<project>/knowledge/inbox/<batch>/` source package；`runs/<project>/knowledge/processed/<date>/` image processed JSON；`runs/<project>/knowledge/manifests/<date>/` manifest；`<project>/knowledge/index/` 派生索引。
- 预计产出目录/文件：`index.md`、`assets/*`、`manifest.json`、processed JSON、可选 `<project>/outputs/kb-sync/<batch>/sync-report.md`。
- 验证命令/人工检查：`prepare-pdf`、`ingest`、`index --rebuild fts`、`search --modes str,fts --modality all`、`read --path`、`bash scripts/validate.sh --quick`；人工检查 Markdown 图片相对路径可打开。
- 风险与停止条件：PDF 工具缺失、OCR 依赖缺失、生成 Markdown 引用断链、搜索无法命中图片、`validate.sh --quick` 失败、发现需要覆盖/删除已有事实源时停止。
- 需要确认的问题：进入实现前需要用户明确说“执行/落地”；启用 vision caption 或全量 vector 另行确认。

## 背景与目标

- 用户目标：把运营 PDF 从文本到图片完整写入 `shuheng` 知识库，后续能理解文档正文、回看本地图片、按图片 OCR/标签搜索，在生成公众号/朋友圈/活动 SOP 内容时复用。
- 当前问题：现有 `kb-runtime process` 对 PDF 只抽文本；PDF 内嵌图片不会本地化，不会生成 Markdown 图片引用，也不会触发图片 OCR/tag/vision。
- 预期收益：PDF 入库从“文本索引”升级为“图文 source package + 图片可检索资产”，同时保持项目 scope、owner 和运行态边界清楚。

## 现状

- 当前入口：`.bin/agent_python kb-runtime` 解析 `--project` 后进入 `apps.knowledge.cli`。
- 当前配置：`configs/knowledge-models.yaml` 的顶层 `medium/high` 列出全部模型；每档使用一层 `consumer: model-name` K:V 和一个 `enabled` consumer 列表，处理、检索和 PDF 策略由 `configs/knowledge.yaml` 维护。
- 当前运行态：processed 和 manifests 写入 `runs/<project>/knowledge/`；索引写入 `<project>/knowledge/index/`；模型 cache 写入 `.cache/knowledge/models/`。
- 当前验证方式：`kb-runtime status/doctor/process/ingest/index/search/read`，以及 `bash scripts/validate.sh --quick`。
- 已知脏改或回归约束：当前 worktree 已有无关的 skill/routing/design 改动，PDF ingest 实现不得触碰这些无关文件；`shuheng` 当前 KB doctor 存在旧 source drift，正式验收时需要处理或单独记录。

## 证据清单

| 类型 | 路径 / 命令 | 结论 | 状态 |
| --- | --- | --- | --- |
| 入口 | `.bin/agent_python kb-runtime` | 命令 id 直达 `apps.knowledge.cli` | 已回读 |
| 配置 | `configs/knowledge-models.yaml`、`configs/knowledge.yaml` | 顶层 `medium/high` 两档通过 `--model-profile` 选择；模型名保持一层 K:V，启用项集中写在档内 `enabled` 列表 | 已回读 |
| 处理实现 | `wb/knowledge/processing.py` | PDF 只走文本抽取；图片 OCR 只对独立图片触发 | 已回读 |
| 索引实现 | `wb/knowledge/indexing.py` | processed JSON 的 `text/ocr_text/visual_summary/merged_json` 会进入索引 | 已回读 |
| 搜索实现 | `wb/knowledge/searching.py` | 默认融合 `str/bm25/vector`；基础验收可使用 `--modes str,fts` 避免模型下载影响 | 已回读 |
| 项目 scope | `configs/projects/shuheng.yaml` | `knowledge`、`knowledge_runs`、`outputs` bucket 已声明 | 已回读 |
| skill access | `configs/skills.yaml#skills.wb-knowledge` | `knowledge_root/runs/run_journal` 稳定根已声明，内部目录由 runtime 派生 | 已回读 |
| 用户材料 | 两个 Downloads PDF | SOP PDF 有文本和内嵌图片，公众号节奏 PDF 主要是文本 | 已检查 |

## 设计前提

- 目录层级约束：共享实现只进 `wb/knowledge/`；`apps/knowledge/` 只放 wrapper、配置、README 和测试说明；`workbench/wb-knowledge/` 只放 skill contract，不放大段业务实现。
- Git / runs / workspace / outputs 边界：source package 写入 `<project>/knowledge/inbox/<batch>/`；processed、manifests、logs、tmp 写入 `runs/<project>/knowledge/`；人工报告写入 `<project>/outputs/kb-sync/<batch>/`；索引写入 `<project>/knowledge/index/`。
- 不做事项：不新增 project；不新增独立 skill；不把 Downloads 作为长期事实源；不把模型 cache 写进 `knowledge/index` 或 `runs`；不默认 vector rebuild。
- 安全红线：任何写入必须 `--allow-write`；不记录 token、cookie、webhook、private key、完整 JWT；用户材料含敏感链接时只按现有 sensitive scan 处理，报告中不扩散秘密值。

## Minimality Check

- 是否真的需要新增 `app`、`skill`、`script`、`rule`、`config`、依赖或 wrapper：不需要新增 app/skill/wrapper；需要新增 `wb/knowledge/pdf_ingest.py` 和少量配置，因为现有 PDF 仅文本抽取无法生成图文包。
- 现有 `wb-*` owner、已有 skill/reference、shared runner 或输出目录是否已覆盖：`wb-knowledge` 已覆盖 KB ingest/index/search；缺的是 PDF prepared ingest adapter。
- 不新增资产的替代方案：手工用 `pdfimages/pdftotext` 生成目录再 `ingest`。被否，因为不能稳定生成 manifest、OCR/tag、路径引用和项目 scope 日志。
- 必须新增的原因：需要把 PDF 文本、图片、页码、上下文、processed record 绑定成可重建、可审计的 source package。
- 有意简化或延后项的 ceiling / trigger / upgrade path：P1 只做 OCR + 规则标签；当用户需要“图片语义描述/物体识别/封面风格”时启用 P3 vision caption。
- 明确不允许压缩的边界：项目 scope、`--allow-write`、source readback、sensitive scan、验证命令、Git dirty worktree 边界。

## 目标目录

```text
wb/knowledge/
  pdf_ingest.py              # PDF prepared package 生成器
  processing.py              # 复用 OCR/tag/image record
  cli.py                     # prepare-pdf 子命令
  doctoring.py               # PDF/OCR 工具诊断

apps/knowledge/
  cmd/kb-runtime             # 只做 wrapper，不放实现
  conf/base.json          # processing.pdf 默认配置
  README.md                  # CLI 示例
  tests/                     # fixture 或说明

workbench/wb-knowledge/
  SKILL.md                   # PDF 图文入库流程说明

<project>/knowledge/inbox/<batch>/
  index.md
  manifest.json
  assets/

runs/<project>/knowledge/
  processed/<date>/
  manifests/<date>/
  tmp/
  logs/

<project>/outputs/kb-sync/<batch>/
  sync-report.md             # 可选人工报告
```

## 脚本归属与可移植性

- skill-local scripts：无。本能力是 KB runtime 核心能力，不是某个 skill 的可移植脚本。
- 仓库根 shared scripts：无新增。验证继续走 `scripts/validate.sh`。
- 外部底层依赖：Poppler 工具 `pdfimages`、`pdftoppm`、`pdfinfo`；Python 依赖 `pdfplumber`、`Pillow`；OCR 推荐 `rapidocr-onnxruntime`。
- 允许重复的原因：n/a。
- 不复制的底层能力：不复制 Poppler 或模型文件；不把 `lark-doc` 图片本地化逻辑搬进 KB，仅复用“本地 assets + manifest”的设计思想。

## 配置模型

- 配置加载顺序：模型从 tracked `configs/knowledge-models.yaml` 加载并可叠加忽略的本机同名 YAML；处理默认值由 `configs/knowledge.yaml` 提供，显式 CLI 参数覆盖 batch/file 行为。
- PDF 默认策略在 `wb/knowledge/config.py` 中维护：

```json
{
  "extract_text": true,
  "extract_images": true,
  "render_pages_fallback": true,
  "image_ocr": true,
  "rule_tags": true,
  "vision_caption": {
    "enabled": false
  }
}
```

- 本机配置：如需离线或禁用图片 OCR，使用显式 CLI 或进程环境变量；不引入本机 JSON 配置或 secret。
- schema / policy：`prepare-pdf` 必须校验 project、PDF 存在、batch slug 合法、输出目录是否已存在；已存在时默认失败，除非未来新增 `--resume` 或 `--overwrite` 并单独确认。
- secret 处理：不在 manifest/report 中输出敏感参数；PDF 原路径可记录为本地来源，远端链接按 sensitive scan 处理。

## 功能边界

- 核心能力：PDF -> source package -> processed image records -> FTS/catalog/graph 索引 -> search/read 回读。
- 只读能力：`prepare-pdf --dry-run` 或不带 `--allow-write` 时只返回计划和依赖状态，不写文件；`doctor --models` 显示 PDF/OCR 工具状态。
- 写入能力：`prepare-pdf --allow-write` 写 `<project>/knowledge/inbox/<batch>/` 和 processed/manifests；`ingest/index` 仍沿用现有 `--allow-write`。
- 后台任务：无。
- 外部系统交互：无远端写入；模型下载和 vision caption 不在 P1 默认链路。
- 不支持能力：扫描版全页 OCR 到 Markdown 的完美排版；表格精确结构还原；多媒体 caption；自动发布到 Feishu；自动提交。

## PDF Source Package 契约

`prepare-pdf` 生成的 `index.md` 使用 frontmatter 声明来源：

```markdown
---
title: 7.9 周公众号活动节奏
domain: book
modality: doc
tags: [pdf, 公众号, 秒杀, 活动SOP]
source_file: /Users/yang/Downloads/7.9周公众号活动节奏.pdf
source_sha256: ...
producer: kb-runtime
---

# 7.9 周公众号活动节奏

## Page 1

页面文本...

![page 1 image 1](assets/7-9-week-official-account-p001-img001.jpg)
```

`manifest.json` 记录：

- batch、project_id、generated_at、producer、source_file、source_hash。
- pages：页码、文本字符数、图片列表、fallback 渲染状态。
- assets：相对路径、sha256、width、height、page_number、ocr_status、rule_tags、processed_path。
- failures：抽图失败、OCR 缺依赖、文本抽取失败等非阻塞错误。

图片 processed JSON 记录：

- `modality=image`
- `source_path=<asset path>`
- `metadata.tags=[image,pdf,<rule_tags>]`
- `metadata.parent_pdf`
- `metadata.page_number`
- `metadata.markdown_path`
- `content.ocr_text`
- `content.visual_summary` 默认空
- `content.merged_json.rule_tags`
- `content.merged_json.nearby_text`

## 运行态与产物

- 状态：无长期状态；每个 batch 用 manifest 表达处理结果。
- 日志：如需日志写 `runs/<project>/knowledge/logs/`。
- pid / lock：无。
- 临时文件：页面渲染和图片抽取中间文件写 `runs/<project>/knowledge/tmp/<date>/`，成功后清理或只保留 manifest 记录。
- 一次性产物：`<project>/outputs/kb-sync/<batch>/sync-report.md`，用于人工查看，不自动成为事实源。
- 可复用产出晋升：source package 保存在 `<project>/knowledge/inbox/<batch>/`，后续可人工整理晋升到 `domains/book/`。

## 安全与回滚

- 风险等级：中低。本地写入 knowledge source package 和派生运行态，不涉及远端和后台；风险主要是路径污染、重复 batch、索引 drift 和敏感链接扩散。
- 需要确认的动作：覆盖已有 batch、删除旧 source package、启用 vision caption、全量 vector rebuild。
- 回滚方式：删除本轮新增 `<project>/knowledge/inbox/<batch>/` 和 `runs/<project>/knowledge/processed|manifests/<date>/` 中本 batch 记录，重跑 `index --rebuild fts --allow-write`。
- 收口策略：所有写入通过 `kb-runtime --project shuheng ... --allow-write`；源文件和派生索引分离；回答时仍必须回读 `source_path`。

## 优化建议

| 建议 | 价值 | 风险 / 成本 | 阶段 | 是否本轮纳入 |
| --- | --- | --- | --- | --- |
| `prepare-pdf` 显式 source package 生成 | 边界清楚，可审计，可复用现有 ingest | 新增模块和 CLI | P1 | 是 |
| 图片 OCR 缺依赖时降级写 manifest warning | 基础入库不中断 | 图片内容搜索不完整 | P1 | 是 |
| `doctor --models` 增加 PDF/OCR 工具诊断 | 降低运行失败排查成本 | 小改动 | P2 | 是 |
| 修复 `shuheng` 旧 source drift | 让 doctor 回到 green | 可能影响既有索引 | P2 | 待确认 |
| vision caption provider | 图片语义更强 | 模型慢、依赖大、成本高 | P3 | 否 |
| 默认 vector rebuild | 语义搜索更强 | 模型下载/耗时/一致性风险 | later | 否 |

## 实施计划

### P0：设计与命令骨架

- 范围：新增正式设计，定义 CLI、配置和产物契约；实现 `prepare-pdf --help` 骨架。
- 文件：`documents/designs/pending/knowledge-pdf-ingest.md`、`wb/knowledge/pdf_ingest.py`、`wb/knowledge/cli.py`、`wb/knowledge/config.py`、`configs/knowledge-models.yaml`、`apps/knowledge/README.md`、`workbench/wb-knowledge/SKILL.md`。
- 不做：不处理真实 PDF；不写 `<project>/knowledge/inbox`；不改索引。
- 验证命令：

```bash
.bin/agent_python kb-runtime --project shuheng prepare-pdf --help
python3 -m py_compile wb/knowledge/pdf_ingest.py wb/knowledge/cli.py
bash scripts/validate.sh --quick
```

- 预期结果：CLI help 可见，配置可解析，quick gate 通过。

### P1：基础图文入库

- 范围：实现 PDF 文本抽取、图片抽取、页面渲染 fallback、Markdown 生成、图片 OCR、规则标签、processed JSON 和 manifest。
- 文件：`wb/knowledge/pdf_ingest.py`、`wb/knowledge/processing.py`、必要测试或 fixture。
- 不做：不启用 vision caption；不做 vector rebuild；不覆盖已存在 batch。
- 验证命令：

```bash
.bin/agent_python kb-runtime --project shuheng prepare-pdf \
  --file /Users/yang/Downloads/⭐️0709秒杀SOP_优化版.pdf \
  --batch 2026-07-09-flash-sale \
  --allow-write \
  --json

.bin/agent_python kb-runtime --project shuheng prepare-pdf \
  --file /Users/yang/Downloads/7.9周公众号活动节奏.pdf \
  --batch 2026-07-09-official-account \
  --allow-write \
  --json

.bin/agent_python kb-runtime --project shuheng ingest \
  --src <project>/knowledge/inbox/2026-07-09-flash-sale \
  --modality auto \
  --allow-write

.bin/agent_python kb-runtime --project shuheng index \
  --rebuild fts \
  --allow-write

.bin/agent_python kb-runtime --project shuheng search \
  --query "7.9 秒杀 活动节奏" \
  --modality all \
  --modes str,fts \
  --json
```

- 预期结果：SOP PDF 的图片落到 `assets/`，Markdown 相对链接存在，搜索能命中文档和至少一条图片记录；公众号节奏 PDF 即使无内嵌图片也能生成文本 Markdown。

### P2：诊断、索引健康和报告

- 范围：补 PDF/OCR 工具 doctor；生成可选 `sync-report.md`；处理或记录 `shuheng` 旧 source drift。
- 文件：`wb/knowledge/doctoring.py`、`wb/knowledge/pdf_ingest.py`、`apps/knowledge/README.md`、`workbench/wb-knowledge/SKILL.md`。
- 不做：不自动删除旧索引；不自动安装依赖。
- 验证命令：

```bash
.bin/agent_python kb-runtime --project shuheng doctor --models --json
.bin/agent_python kb-runtime --project shuheng search --query "抢购成功截图" --modality all --modes str,fts --json
git status --short runs
```

- 预期结果：doctor 能显示 Poppler/RapidOCR 可用性；运行态文件不进入 Git；旧 source drift 如未修复，在报告中明确列为剩余风险。

### P3：vision caption 扩展

- 范围：在 `processing.pdf.vision_caption.enabled=true` 时对图片调用本地或 API caption provider，写入 `visual_summary`。
- 文件：`wb/knowledge/processing.py`、`wb/knowledge/pdf_ingest.py`、配置和文档。
- 不做：不把 caption 作为 P1 入库必需条件；不在 M1 Pro 16G 上默认下载/加载大模型。
- 验证命令：待 provider 确认后补充。
- 预期结果：caption 失败只写 warning，不影响 OCR/tag/Markdown/索引。

## 实现交接

- 下一步模式：用户确认后进入 `wb-work mode=implement`，按 P0/P1 落地。
- 需要逐文件实现计划：是。涉及新模块、CLI、配置、文档和运行态写入，执行前应给 Execution Preview。
- TDD 或验证顺序：先 CLI/help 和 py_compile；再最小 fixture；再两个真实 PDF smoke；最后 quick gate。
- 提交策略：无用户明确 commit 指令时不提交；若提交，只 add 本轮 knowledge/design 文件，避开当前无关 dirty files。
- 交接给执行者的关键上下文：project 固定 `shuheng`；vision caption 默认关闭；基础验收使用 `--modes str,fts`；vector/reranker 不参与 P1 通过标准。

## 执行偏离处理

- 偏离触发：Poppler 工具行为与预期不一致；PDF 无法抽图；OCR 依赖不可用；`shuheng` 索引 drift 阻塞 doctor；真实 PDF 含敏感链接导致 sensitive scan 失败；需要覆盖 batch。
- 处理方式：暂停当前阶段，回写本文 Proposed Plan 或阶段计划，判断是否需要用户确认。
- 需回写位置：Proposed Plan、PDF Source Package 契约、实施计划、实现门禁。
- 停止条件：需要删除/覆盖事实源、启用重模型、远端写入、全量 vector rebuild 或修改无关 dirty 文件。

## 验收标准

- 命令：`prepare-pdf`、`ingest`、`index --rebuild fts`、`search --modes str,fts` 和 `bash scripts/validate.sh --quick` 通过。
- 文件：`<project>/knowledge/inbox/<batch>/index.md`、`assets/`、`manifest.json` 存在；Markdown 图片链接相对路径有效。
- 状态：processed JSON 写入 `runs/<project>/knowledge/processed/<date>/`；manifest 写入 `runs/<project>/knowledge/manifests/<date>/`。
- 日志：失败项只进入 manifest/report，不吞错。
- 不变量：`apps/` 不承载核心 Python 实现；`runs/` 不进 Git；`workbench/wb-knowledge` 不放运行脚本；vision caption 默认关闭。

## 实现门禁

| 门禁 | 当前结论 | 证据 | 状态 | 未通过需回答的问题 |
| --- | --- | --- | --- | --- |
| 事实源 | 入口、配置、处理、索引、搜索、project scope 已回读 | 证据清单 | pass | |
| 存储边界 | source package、runs、outputs、index、cache 已分清 | 设计前提、目标目录 | pass | |
| 脚本归属与可移植性 | 核心实现归 `wb/knowledge`，无 skill-local 脚本 | 脚本归属节 | pass | |
| 设计深度 | standard，跨少量模块且有写入和回滚 | 结论 | pass | |
| 风险与权限 | 本地写入需 `--allow-write`，高风险另行确认 | 安全与回滚 | pass | |
| Proposed Plan 完整性 | 推荐路径、范围、阶段、边界、验证、回滚已写清 | Proposed Plan | pass | |
| 任务实现地图完整性 | 影响范围、数据、产物、验证和停止条件已写清 | 任务实现地图 | pass | |
| 最小性检查 | 不新增 app/skill，只补 KB adapter | Minimality Check | pass | |
| 阶段切片 | P0/P1/P2/P3 分开风险面 | 实施计划 | pass | |
| 验证命令 | 每阶段有命令或人工检查点 | 实施计划、验收标准 | pass | |
| 回滚边界 | 代码回滚和 batch 运行产物清理已说明 | 安全与回滚 | pass | |
| 实现交接 | 下一步进入 `wb-work mode=implement`，复杂任务需紧凑 Execution Preview | 实现交接 | pass | |
| 自我进化候选 | 暂不触发，待 P1 实现和复盘后再判断 | 复盘与学习候选 | n/a | |

## 复盘与学习候选

- 是否触发自我进化门禁：否。
- 触发原因：本设计是单项功能契约，尚无重复摩擦或实现复盘证据。
- 来源证据路径：`documents/designs/pending/knowledge-pdf-ingest.md`。
- 可复用模式：PDF/图片类素材先生成 prepared source package，再走统一 KB ingest/index。
- 不应沉淀内容：这两个 PDF 的具体活动内容、私有链接、临时 batch 名。
- candidate 路径：n/a。
- promotion_target：n/a。
- validation：P1/P2 执行后再评估。
- user_confirmation：n/a。
