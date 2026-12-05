# Knowledge

`apps/knowledge` 是知识库运行 app 壳，命令名继续保留 `kb-runtime`。Python 实现位于本目录 `apps/knowledge/`，本目录只放 app manifest、wrapper、词表、文档和测试说明；人维护配置统一归 `configs/`。

```bash
.bin/agent_python kb-runtime --project all status --json
.bin/agent_python kb-runtime --project <project> --model-profile medium status --json
.bin/agent_python kb-runtime --project <project> --model-profile high status --json
.bin/agent_python kb-runtime --project <project> process --file <project>/knowledge/inbox/<batch>/example.png --json
.bin/agent_python kb-runtime --project <project> prepare-pdf --file /Users/yang/Downloads/example.pdf --batch <batch> --json
.bin/agent_python kb-runtime --project <project> prepare-pdf --file /Users/yang/Downloads/example.pdf --batch <batch> --allow-write --json
.bin/agent_python kb-runtime --project <project> curate scaffold --from <batch> --domain <domain> --slug <slug> --allow-write --json
.bin/agent_python kb-runtime --project <project> curate validate --path runs/<project>/knowledge/curation/<date>/<slug>-curated.md --json
.bin/agent_python kb-runtime --project <project> curate commit --path runs/<project>/knowledge/curation/<date>/<slug>-curated.md --allow-write
.bin/agent_python kb-runtime --project <project> ingest --src <project>/knowledge/inbox/<batch> --modality auto --limit 20 --resume --allow-write
.bin/agent_python kb-runtime --project <project> index --rebuild vector --allow-write
.bin/agent_python kb-runtime --project <project> search --query "workbench" --json
```

配置所有权固定如下：

- `configs/knowledge-models.yaml`：模型配置；顶层 `medium`（Mac M1 Pro 16G）和 `high`（Mac M4 Pro 24G）用一层 `consumer: model-name` K:V 列出全部受支持模型，`enabled` 列出该档实际启用的 consumer，`profile` 选择当前档位。
- `configs/knowledge.yaml`：处理、检索、索引、存储、安全和共享 source 配置。
- `configs/knowledge.yaml#sources`：`--project all` 或无项目上下文时的共享 source/domain 映射；具体项目优先读取项目登记中的 knowledge references。
- `apps/knowledge/conf/jieba-domain-terms.txt`、`apps/knowledge/conf/fts-stopwords.txt`：分词词典和 FTS 停用词，是 runtime 直接读取的数据。

知识库配置由 doctor 校验两个档位、模型键、`enabled` consumer、映射重复项和词表存在性。模型 key 表示消费者，value 是模型名；adapter 类型属于代码实现，处理与检索参数在 `configs/knowledge.yaml`。

模型从 tracked `configs/knowledge-models.yaml` 加载，并可由忽略的 `configs/local/knowledge-models.yaml` 选择本机档位或声明完整 custom 配置。档位选择优先级为 `--model-profile` > `WB_KNOWLEDGE_MODEL_PROFILE` > 根 `.env` > YAML `profile` > `medium`。旧的 `KNOWLEDGE_RUNTIME_CACHE_DIR` 仅保留兼容；设备、cache、语言等单进程运行覆盖继续使用 `WB_KNOWLEDGE_*` 环境变量。

项目 knowledge 使用共享 runtime + 项目 scope：

```bash
.bin/agent_python kb-runtime --project <project> status --json
.bin/agent_python kb-runtime --project <project> search --query "图书运营" --json
.bin/agent_python kb-runtime --project <project> ingest --src <project>/knowledge/inbox/<batch> --modality auto --allow-write
.bin/agent_python kb-runtime --project global status --json
```

项目解析优先级为 `--project`、cwd/input path、producer/context（如进程 `WB_PROJECT`）、根 `.env` 的 `WB_PROJECT`；解析结果在 status/doctor/log 中输出 `source`，完整契约见 `documents/designs/contracts/workbench-project-context-resolution-design.md`。无法解析项目时，除 `--help` 和无参数帮助外均失败。新增 KB runtime、图片/视频/文本处理、源数据入库、搜索、索引、read、sync、rerank 相关共享实现必须放在 `wb/knowledge/`。项目 knowledge 顶层只保留 `inbox/`、`mirror/`、`domains/`、`archive/`、`index/`；处理后的可重建 JSON 和 manifest 写入 `runs/<project>/knowledge/{processed,manifests}/<date>/`，并同步记录到 `runs/<project>/wb-knowledge/<date>/events.jsonl`；检索索引写入 `<project>/knowledge/index/`，FTS 写入 `index/fts/`。为兼容现有索引，`medium` 向量索引继续写 `index/vector/`，`high` 写 `index/vector/high/`，避免 768/1024 维向量混用。OCR / embedding / reranker 模型 cache 全项目共享写入 `WB_ROOT/.cache/knowledge/models/{ocr,embedding,reranker}/`。未声明目录不得作为 knowledge 写入或检索事实源。

PDF 图文入库使用 `prepare-pdf` 生成 source package：`index.md`、`assets/`、`manifest.json` 写入 `<project>/knowledge/inbox/<batch>/`，图片 processed JSON 和运行 manifest 写入 `runs/<project>/knowledge/processed|manifests/<date>/`。OCR 模型来自 `configs/knowledge-models.yaml`；`medium` 使用 Det/Rec `PP-OCRv6 small`、Cls `PP-OCRv4 mobile`，`high` 使用 Det/Rec `PP-OCRv6 medium`、Cls `PP-OCRv5 server`。RapidOCR、ONNX Runtime、中文 `ch` 等参数来自 `configs/knowledge.yaml` 和可选进程环境覆盖。`index.md` 会在每张图片后写入 OCR 文本、状态、confidence 和规则标签；vision caption 仍是扩展项，两个档位均只列型号、不默认启用。命令默认 dry-run，不写盘；正式写入必须带 `--allow-write`。写入后按需运行：

```bash
.bin/agent_python kb-runtime --project global index --rebuild fts --source all --allow-write
.bin/agent_python kb-runtime --project global search --query "公众号 秒杀" --modes str,fts --modality all --json
```

领域知识建设使用 `curate` 契约：`scaffold` 从 source package 生成草稿骨架，正文由上层 agent 或人工填充；`validate` 只读校验 frontmatter、枚举、source 和 provenance asset 是否真实存在；`commit` 校验通过后写入 `domains/<domain>/<slug>.md` 并刷新现有索引。`curate` 不调用 LLM，也不移动 `inbox/<batch>/` 证据包。

Lark raw source package 与 clean mirror 分层：

- `<project>/outputs/lark-knowledge/` 保存 raw source package：同步 JSON、节点树、固定名 `content.md` 和图片资产。
- `kb-runtime mirror promote` 将一个 raw package 晋升到 `<project>/knowledge/mirror/<namespace>/`。
- `kb-runtime mirror normalize` 用于把旧的多 namespace mirror 原子转换为 clean mirror。
- clean mirror 一个有正文的飞书 `docx` 对应一个 `<标题>__<node-token>.md`；空节点和非 `docx` 不生成伪 Markdown。
- clean mirror 只含具名 Markdown 和本地资产；同步 JSON、`sync-summary.md`、固定名 `content.md` 不得进入。
- `<project>/outputs/lark-knowledge/` 是待晋升源数据包，reference 扫描必须排除，避免绕过 `sn-knowledge` 与 canonical mirror 重复入库。
- 晋升过程写 manifest 到 `runs/<project>/knowledge/manifests/`，完成后自动刷新现有 FTS/graph/vector 索引。

```bash
.bin/agent_python kb-runtime --project global mirror promote \
  --src outputs/global/imports/team-learning \
  --namespace team-learning \
  --allow-write
```
