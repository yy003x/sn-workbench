---
design_id: workbench-configuration-contract
design_type: architecture
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-07-27
---

# Workbench 配置分层契约

## 目标

配置按“谁会修改、在哪个范围生效”划分，不按代码 owner 机械拆目录。人读配置保持少、平、可覆盖；机器数据靠近消费者。

## 存储边界

| 资产 | 位置 | Git | `schema_version` | 本机覆盖 |
| --- | --- | --- | --- | --- |
| 共享人读配置 | `configs/<owner>.yaml` | 跟踪 | 禁止 | 可选 |
| 项目人读配置 | `configs/projects/<project>.yaml` | 跟踪 | 禁止 | 不单独复制；由 owner 本机层覆盖 |
| 本机人读配置 | `configs/local/<owner>.yaml` | 忽略 | 禁止 | 本身即覆盖层 |
| Secret | `.env` / secret store | 忽略 | 不适用 | 是 |
| 机器配置、协议、固定数据 | `apps/<owner>/conf/` | 跟踪 | 协议确需版本时允许 | 否 |
| Skill 协议与 Source 资产 | `public/<skill>/`、`workbench/<skill>/`、`skills/<project>/<skill>/` | 跟踪 | 按协议决定 | 否 |

JSON 用于必须由程序消费的 schema、固定机器协议、模板和结构化数据；人读运行配置统一用 YAML。Workflow 编排约定不因其结构化而自动升级为 JSON Manifest。Workbench 不引入 TOML，外部工具强制要求时保留其原生格式。

## 内容约束

- tracked 人读 YAML 的第一条非空行必须为 `# 用途：...`，说明该文件影响的运行或使用体验；验证器对此报错。
- 用途后按实际情况写 `# 本机覆盖：...` 和 `# 可选值：...`。受限枚举、数值范围、空对象的继承含义或非显然默认值，紧挨对应 section 写 YAML 注释。
- 注释只服务阅读，不新增无 consumer 的 `description`、`note` 等配置字段；没有受限可选值时可以省略“可选值”行。
- `configs/**/*.yaml` 不写 `schema_version`、生成时间、标准目录展开值或可从文件名推导的 id。
- `<project>` 同时表示 project id 和仓库根下的同名目录。项目文件默认只写 `title`、`domain` 和真实差异；`root` 禁止配置，标准路径与 Knowledge 引用由 loader 推导。
- 不创建空占位文件；不足以形成独立 owner 或覆盖边界的配置并入现有文件。
- 不因“文件更少”合并无关 owner。
- Secret、token、外部直接标识符不得进入 tracked 配置。
- 机器配置不接受 `configs/local` 覆盖；如果机器数据需要日常调整，应迁回人读配置面。

## Skill 控制与数据目录契约

`configs/skills.yaml` 是全部 source skill 的结构 Scope、依赖、启用状态、业务适用项目和可选稳定
数据根的唯一人读配置源：

- 顶层固定为 `skills`，每个 `skills.<id>` 必须显式声明 `enabled` 和
  `structure.scope: public|workbench|project` 及 `structure.dependencies`。
- 所有 source skill 都必须登记；Project Scope 必须声明唯一 `structure.project`，并使业务
  `projects` 等于该 project id；其值来自 `configs/projects/*.yaml`。
- Source 与各 Host `skills/` Projection 只能由结构 Scope 推导；Projection 不得成为 Source。
- 只有需要集中数据目录契约的 skill 才声明 `data`；未声明时 skill 仍可启用。
- 声明 `data` 时必须声明 `owner`，并与
  `apps/workspace/conf/managers.yaml` 的 manager id 对齐。
- `data` 只允许 `sources`、`input`、`process` 和 `output`；`input` 只登记
  运行时真实读取根，`process` 登记执行过程与 `run_journal` 根，`output`
  登记正式结果根。
- 路径只使用 `<repo>` 和 `<project>`，且必须从 `<repo>` 开始。
- 不展开 `logs`、`tmp`、`state`、`cache` 等 skill 内部逻辑子目录。
- 本文件不加载 local override。

不得在 skill 目录或 app conf 另建平行的 owner、项目范围或目录配置。owner
路径由 `configs/skills.yaml#skills.<id>.data` 动态推导；manager 的固定入口、
实现归属和默认项目保留在 `apps/workspace/conf/managers.yaml`。

## 加载与优先级

```text
共享配置 < 项目差异 < 本机覆盖 < process env < CLI
```

具体 owner 可以少用某层，但不得新增平行事实源。Loader 必须：

1. 明确唯一默认路径；
2. 只叠加约定层；
3. 在 status/doctor 中展示实际 sources；
4. 对缺失必要字段报直接错误；
5. 不把 owner、scope 等治理元数据升级为与当前操作无关的通用门禁。

## 一致性要求

配置结构或落点变化时同时满足：

1. 判断 human / project / local / secret / machine 分类；
2. 登记唯一 consumer 和 loader；
3. 保证同一事实只有一个读取入口；
4. 让 `configs/README.md` 与实际目录一致；
5. 添加最小解析或消费者测试；
6. 运行 `config-doctor`、root layout 和相关入口验证。
