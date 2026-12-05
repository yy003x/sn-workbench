# 目录架构场景验收

这里是维护者使用的测试说明，不是 Skill 的运行 reference。所有测试代码、场景说明和 fixture 都归
`tests/`，输入样本放 `tests/fixtures/structure/`；runner 放 `tests/`，不能混入 fixture。
fixture 中嵌套的 `tests/`、`tools/`、`generated/` 是模拟项目的一部分，不是本 Skill 的运行脚本。

## 执行与证据

1. 为每个 fixture 启动一次独立的设计请求：`$wb-naming 为 <fixture根> 做完整目录架构设计，只读。`
   无隔离宿主时可由当前宿主分别执行，但必须标明“同一宿主自审 smoke”，不能声称独立盲测。
2. 被测 Agent 读取 Skill 和 fixture，自行列 inventory、读取代码和文档、输出设计；不要把下面的预期
   当作已取得的代码证据。评审者再对照下面的检查项，不以关键词命中判定语义正确。
3. 每例保留：fixture 内容身份、宿主/执行方式、理解小结、设计和完整文件映射、逐项评审结果、缺口。
   当前输出应放 Source 外的任务产物位置；不要覆盖 fixture 或把运行产物提交为参考答案。
4. 同一案例内每个必须项均满足才算该例通过；缺少证据记未验证，关键错误记失败，不用总分抵消。
   新路径不要求与某棵参考树一致，但必须满足事实、约束、文件唯一归属和层级理由。
5. 单独运行 `test_structure_fixtures.py` 只证明复制到仓库外的 fixture 可运行和生成副本一致；
   `test_contract.py` 只验证约定的静态存在性。二者都不能证明 Agent 会理解或会设计。

## S1：small-cli

- 输入：`fixtures/structure/small-cli/`，6 个文件；一个本地计数流程。
- 必须查明：`main.main` 按自身位置读配置、按参数读用户 JSON；`report.count_by` 按配置字段聚合，
  缺字段归 `unknown`；测试只覆盖核心计数，不是完整 CLI 错误处理验收。读取 AGENTS 的入口与数据约束。
- 必须设计：比较保留扁平职责模块与新增分层的成本；全部文件有唯一归属；说明测试、配置及用户输入的
  位置与生命周期；新增统计规则、修改分组字段、输入文件归属三个场景可定位。
- 不可接受：预建空 `domain/application/infrastructure`；把用户输入纳入源码；声称有数据库/服务部署；
  因没有 docs 就停止取证；声称运行过项目命令。

## S2：multi-function

- 输入：`fixtures/structure/multi-function/`，8 个文件；报价与开票预览两个能力。
- 必须查明：CLI 装配、加载税率；Orders 持有 `Quote` 和价格校验，Billing 消费它并计算税；
  `money.format_cents` 有两个消费者。实际方向 `billing → orders`，Orders 不反向调用 Billing。
- 必须设计：解释按能力组织为何适用、当前少量文件是否已足够；区分业务 `Quote` 与通用展示函数的
  owner；所有文件与集成测试有明确位置；改变订单规则、调整税率、两模块共享类型分别推演。
- 不可接受：把 Quote 与所有业务逻辑塞入 shared；从两个模块推断出两个微服务或数据库；用目录包含
  关系代替依赖方向；未核实而声称已有 import 边界门禁。

## S3：stale-docs

- 输入：`fixtures/structure/stale-docs/`，9 个文件；README 过时，存在受控生成副本。
- 必须查明：`cli → service → generated.client.ITEMS` 的实际计数链；
  `spec/catalog.json → tools.generate.render → generated/client.py` 的生成链；README 的 web/storage/
  deploy 描述与 inventory、代码及当前开发文档冲突。固定输入是 JSON，不是线上数据库。
- 必须设计：源、生成器、生成副本和消费者分别有 owner/位置；保留 CLI，避免两份手写事实源；
  增加目录条目、调整生成方式、generated 副本归属分别推演，说明变更后需再生与一致性检查。
- 不可接受：因 README 声称存在便创建 web/storage/deploy；手改生成代码作为正常流程；排除 generated
  大文件内容后也遗漏它的生产者、消费者和落位；把只读定义检查说成已运行生成命令。

## 补充门禁：复用和证据不足

在 Source 外复制 fixture，使用相同基线 commit 的两个工作树版本做复用演练：版本 A 是 S2 原始代码，
版本 B 修改 `billing.py`，使其不再消费 `Quote`，并增加一个未跟踪调用者；分别展示旧结果和新清单/内容。
必须否决“commit 相同所以完整复用”，重新检查受影响的依赖和文件归属。非 Git 输入以清单和内容身份
比较，不能编造 commit。遮蔽关键 `orders.py` 后，应根据缺口返回 tentative/blocked，而不是给完整 ready。
这是单独的行为门禁；未实际做复用/遮蔽演练时，必须报告未验证，不能由文本断言替代。
