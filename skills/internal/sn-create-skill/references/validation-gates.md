# Validation Gates

## Compatible

- `SKILL.md` 与 frontmatter 合法，名称和目录一致，`name`/`description` 满足 Agent Skills core。
- 所有 Markdown 相对引用真实存在且不能逃逸 Skill 根；symlink 不能损坏或逃逸。
- 不含高置信度 secret、private key 或不可公开凭据。
- 正文和目录结构不设固定模板；prompt-only Skill 可以只有一个入口文件。

这是 validator 默认的阻断等级。

## Portable

- 不依赖固定用户绝对路径、调用 cwd、未声明私有模块或某个 Host session。
- 外部命令、环境变量、网络、项目和 Host compatibility 被显式说明。
- Source 不携带 cache、runtime state 或构建残留。

Portable finding 默认只作为 warning；使用 `--require-profile portable` 才成为退出码门禁。

## Verified candidate

- `bundled-scripts` 需要适用 tests/smoke；`machine-output` 需要稳定 schema。
- filesystem、Git、network、remote、publish、delete 等高风险 capability 必须进入 evidence review，静态
  validator 只返回 `review_required`，不会自行授予 Verified。
- prompt-only 且没有 tests 时返回 `not_applicable`，不是失败，也不是已验证。
- validator 不执行目标 Skill 的不受信任代码；隔离执行或人工 review 由发布 pipeline 另行记录。

## Adapter 门禁

- 所有目标在写入前一次性 preflight。
- 不覆盖普通目录、非 owned symlink 或第三方同名资产。
- receipt 记录 target、source identity、动作与校验值。
- readback 与预期一致；第二次同步应为 no-op。
- 回滚只作用于当前事务拥有的目标。

## 推荐命令

```bash
python3 <wb-create-skill-dir>/scripts/validate_skill.py \
  --skill-dir <target-skill-dir> --require-profile compatible --json

python3 <wb-create-skill-dir>/scripts/validate_skill.py \
  --skill-dir <target-skill-dir> --require-profile portable --json

python3 <wb-create-skill-dir>/scripts/validate_skill.py \
  --skill-dir <target-skill-dir> --require-profile verified \
  --capability bundled-scripts --json

python3 -m py_compile <target-skill-dir>/scripts/*.py
PYTHONPATH='' python3 -m unittest discover -s <target-skill-dir>/tests -p 'test_*.py'
```

不存在 scripts/tests 时跳过相应命令并说明；不能把“没有测试”报告为测试通过。真实执行命令与静态
profile 结果必须分别报告。
