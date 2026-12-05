#!/usr/bin/env bash
set -euo pipefail

ORIGINAL_CWD="$(pwd -P)"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SKILL_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
PYTHON_COMMAND="${PYTHON_BIN:-python3}"
UNDERSTAND_CMD=("$PYTHON_COMMAND" "$SCRIPT_DIR/understand.py")
MODEL_STAGE_CMD=("$PYTHON_COMMAND" "$SCRIPT_DIR/model_stage.py")
PROMPT_DIR="$SKILL_DIR/prompts"
PRINT_PROMPT=0
REPOSITORY=""

usage() {
  cat <<'EOF'
Usage:
  inspect.sh [--repo DIR] --print-prompt <workflow> [task text]

Workflows:
  summary       Summarize repository structure and entrypoints.
  understand    Extract repository evidence, then produce a full report.
  explain-code  Explain a file, symbol, call chain, or config flow.
  read-doc      Read and explain a known local document.
  review        Review current diff without modifying files.
  test-cmd      Discover test/lint/build commands without running them.
  docs          Review docs, TODOs, stale areas, and README gaps.
  feedback      Triage incoming review feedback.
  diagnose      Diagnose an error, failure, or unexpected repository behavior.
  ask           Free-form local read-only question.

understand 和 investigate(review|diagnose|feedback) 会生成闭合的 SubagentRequest/v2，由加载本 skill 的
宿主通过原生 fresh subagent 执行；其它 workflow 由当前宿主直接按渲染后的只读 prompt 执行。
--print-prompt 只渲染 prompt，不生成 subagent request。
EOF
}

list_workflows() {
  cat <<'EOF'
summary
understand
explain-code
read-doc
review
test-cmd
docs
feedback
diagnose
ask
EOF
}

normalize_workflow() {
  case "$1" in
    summary|project-summary|structure) echo "summary" ;;
    understand|repository) echo "understand" ;;
    explain|explain-code|trace|callers) echo "explain-code" ;;
    read-doc|document) echo "read-doc" ;;
    review|diff|pr-review) echo "review" ;;
    test|test-cmd) echo "test-cmd" ;;
    docs|doc-map|readme) echo "docs" ;;
    feedback|comments) echo "feedback" ;;
    diagnose|diagnosis|root-cause) echo "diagnose" ;;
    ask) echo "ask" ;;
    *) return 1 ;;
  esac
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --list)
      list_workflows
      exit 0
      ;;
    --repo)
      [[ $# -ge 2 ]] || { echo "ERROR: --repo requires a value" >&2; exit 2; }
      REPOSITORY="$2"
      shift 2
      ;;
    --print-prompt|--dry-run)
      PRINT_PROMPT=1
      shift
      ;;
    --)
      shift
      break
      ;;
    -*)
      echo "ERROR: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      break
      ;;
  esac
done

if [[ -n "$REPOSITORY" ]]; then
  [[ -d "$REPOSITORY" ]] || { echo "ERROR: repository directory not found: $REPOSITORY" >&2; exit 2; }
  REPOSITORY="$(cd -- "$REPOSITORY" && pwd -P)"
elif GIT_ROOT="$(git -C "$ORIGINAL_CWD" rev-parse --show-toplevel 2>/dev/null)"; then
  REPOSITORY="$(cd -- "$GIT_ROOT" && pwd -P)"
else
  REPOSITORY="$ORIGINAL_CWD"
fi

[[ $# -ge 1 ]] || { usage >&2; exit 2; }
RAW_WORKFLOW="$1"
shift
if ! WORKFLOW="$(normalize_workflow "$RAW_WORKFLOW")"; then
  echo "ERROR: unknown inspect workflow: $RAW_WORKFLOW" >&2
  usage >&2
  exit 2
fi

INVESTIGATION_MODE=""
case "$WORKFLOW" in
  review|feedback|diagnose) INVESTIGATION_MODE="$WORKFLOW" ;;
esac

if [[ "$WORKFLOW" != "understand" && -z "$INVESTIGATION_MODE" ]]; then
  case "$WORKFLOW" in
    summary) PROMPT_BASENAME="summary.md" ;;
    explain-code) PROMPT_BASENAME="explain-code.md" ;;
    read-doc) PROMPT_BASENAME="read-document.md" ;;
    test-cmd) PROMPT_BASENAME="test-discovery.md" ;;
    docs) PROMPT_BASENAME="docs-review.md" ;;
    ask) PROMPT_BASENAME="ask.md" ;;
  esac
  PROMPT_FILE="$PROMPT_DIR/$PROMPT_BASENAME"
  [[ -f "$PROMPT_FILE" ]] || { echo "ERROR: prompt file not found: $PROMPT_FILE" >&2; exit 2; }
fi

STAGE_ID=""
if [[ -n "$INVESTIGATION_MODE" ]]; then
  STAGE_ID="wb-repo.investigate"
fi

USER_TEXT="${*:-}"
STDIN_TEXT=""
if [[ ! -t 0 ]]; then
  STDIN_TEXT="$(cat)"
fi
if [[ -n "$USER_TEXT" && -n "$STDIN_TEXT" ]]; then
  USER_TASK="$USER_TEXT"$'\n\n'"$STDIN_TEXT"
elif [[ -n "$USER_TEXT" ]]; then
  USER_TASK="$USER_TEXT"
elif [[ -n "$STDIN_TEXT" ]]; then
  USER_TASK="$STDIN_TEXT"
else
  USER_TASK="按当前 wb-repo workflow 分析目标仓库。"
fi

if [[ "$WORKFLOW" == "understand" ]]; then
  UNDERSTAND_ARGS=()
  if [[ "$PRINT_PROMPT" -eq 1 ]]; then
    UNDERSTAND_ARGS+=(--print-prompts)
  fi
  (
    cd -- "$REPOSITORY"
    printf '%s\n' "$USER_TASK" | "${UNDERSTAND_CMD[@]}" "${UNDERSTAND_ARGS[@]}"
  )
  exit $?
fi

if [[ "$PRINT_PROMPT" -eq 1 ]]; then
  if [[ -n "$STAGE_ID" ]]; then
    printf '%s\n' "$USER_TASK" | "${MODEL_STAGE_CMD[@]}" \
      --stage "$STAGE_ID" \
      --mode "$INVESTIGATION_MODE" \
      --repo "$REPOSITORY" \
      --print-prompt
    exit $?
  fi
  cat "$PROMPT_FILE"
  printf '\n\n## 用户补充输入\n%s\n' "$USER_TASK"
  cat <<'EOF'

## wb-repo 行为约束

- 当前工作目录是 wrapper 通过 `--repo` 或调用位置解析出的目标项目。
- 当前任务是 bounded、shallow 的局部 inspect；找到足以回答问题的直接证据后停止，不构建
  全仓 evidence model，不给 repo-wide 健康、架构或根因结论。
- 可以使用必要的本地只读检查命令，例如 pwd、ls、find、rg、sed、awk、git status、git diff、git log、git show、cat、python 解析。
- 禁止修改、创建、删除、格式化、移动、重命名任何文件。
- 禁止 git add、git commit、git push、git reset、git checkout、git clean、git rebase、git merge、部署、安装依赖或远端写入。
- 如果任务需要修改、验证执行、根因闭环、KB 检索、Git 或 session 运维，明确给出 canonical owner，不要自行越界。
EOF
  exit 0
fi

if [[ -n "$STAGE_ID" ]]; then
  printf '%s\n' "$USER_TASK" | "${MODEL_STAGE_CMD[@]}" \
    --stage "$STAGE_ID" \
    --mode "$INVESTIGATION_MODE" \
    --repo "$REPOSITORY"
  exit $?
fi

echo "ERROR: $WORKFLOW 由当前 host agent 直接执行；脚本入口请使用 --print-prompt 获取闭合指令" >&2
exit 2
