#!/usr/bin/env bash
# make check 的执行脚本：在仓库根目录按顺序运行各项检查。
# 结束时在 stderr 打印两行摘要：check steps（实际执行的步骤）和 skipped（跳过的步骤及原因）。
set -euo pipefail
cd "$(dirname "$0")/.."

steps=()
skipped=()
current=""

summary() {
  local code=$?
  if ((code != 0)) && [[ -n $current ]]; then
    echo "check failed at: $current" >&2
  fi
  echo "check steps: ${steps[*]:-none}" >&2
  if ((${#skipped[@]})); then
    local IFS=","
    echo "skipped: ${skipped[*]}" >&2
  else
    echo "skipped: none" >&2
  fi
}
trap summary EXIT

# step <名称> <命令…>：运行一个步骤，成功后记入摘要。
step() {
  current=$1
  shift
  echo "==> $current" >&2
  "$@"
  steps+=("$current")
  current=""
}

gofmt_clean() {
  local out
  out=$(cd apps && gofmt -l .)
  if [[ -n $out ]]; then
    echo "gofmt 需要格式化：" >&2
    echo "$out" >&2
    return 1
  fi
}

ts_workspace() { # ts_workspace <目录>：typecheck 和 Vitest
  (cd "$1" && npm run typecheck --workspaces --if-present && npm test --workspaces --if-present)
}

ts_clients() {
  # 其他包通过 dist 引用 @snw/api-client，先构建它。
  (cd clients && npm run build -w @snw/api-client)
  ts_workspace clients
}

scripts_lint() {
  (cd agents/python && uv run ruff check --config pyproject.toml ../../scripts &&
    uv run ruff format --check --config pyproject.toml ../../scripts)
  local f
  for f in scripts/*.sh; do
    bash -n "$f"
  done
}

step build-agents make build-agents
step gofmt gofmt_clean
step go-vet bash -c 'cd apps && go vet ./...'
step go-test bash -c 'cd apps && go test -race ./...'
step ts-agents ts_workspace agents/typescript
step ts-clients ts_clients
step py-lint bash -c 'cd agents/python && uv run ruff check . && uv run ruff format --check .'
step py-types bash -c 'cd agents/python && uv run ty check'
step py-test bash -c 'cd agents/python && uv run pytest'
step scripts-lint scripts_lint
if [[ -f apps/api/openapi.yaml ]]; then
  step drift scripts/check-drift.sh
else
  skipped+=("drift（apps/api/openapi.yaml 不存在）")
fi
if [[ ! -f docs/agents.json ]]; then
  skipped+=("layout 的 agents.json 检查（docs/agents.json 不存在）")
fi
step layout uv run --locked --script scripts/check-layout.py
