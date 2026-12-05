#!/usr/bin/env bash
# 启动自检脚本
# 用法：
#   bash scripts/validate.sh          # quick：结构 / 语法 / 配置 / CLI
#   bash scripts/validate.sh --quick
#   bash scripts/validate.sh --e2e     # quick + 外部依赖 / LanceDB
# 退出码：0=通过，非0=失败

set -e

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"
PYTHON_CACHE_DIR="$ROOT_DIR/.cache/pycache"
mkdir -p "$PYTHON_CACHE_DIR"
export PYTHONPYCACHEPREFIX="$PYTHON_CACHE_DIR"
if [ -x "$ROOT_DIR/.venv/bin/python3" ]; then
  export PATH="$ROOT_DIR/.venv/bin:$PATH"
elif [ -x "$ROOT_DIR/.venv/bin/python" ]; then
  export PATH="$ROOT_DIR/.venv/bin:$PATH"
fi

MODE="${1:---quick}"
case "$MODE" in
  --quick|quick) MODE="quick" ;;
  --e2e|e2e) MODE="e2e" ;;
  -h|--help)
    sed -n '1,8p' "$0"
    exit 0
    ;;
  *)
    echo "未知参数：$1"
    echo "用法：bash scripts/validate.sh [--quick|--e2e]"
    exit 2
    ;;
esac

PASS=0
WARN=0
FAIL=0
APP_PYTHONPATH="$ROOT_DIR"
SN_CLI="${SN_CLI_BIN:-sn-cli}"
SCHEDULER_GLOBAL_CONFIG="configs/schedule.yaml"
BOOTSTRAP_SCRIPT="scripts/bootstrap.sh"
AGENT_PYTHON_BIN=".bin/agent_python"
EXTERNAL_BIN_DIR=".bin"
# Phase 5：`python` 透传 id 已退役；-m / 命令 id 走统一入口，
# -c 与 heredoc 形态使用 --print-python 派生的 venv python（PYTHONPATH 在此显式注入）。
export PYTHONPATH="$APP_PYTHONPATH${PYTHONPATH:+:$PYTHONPATH}"
PYTHON="$("$ROOT_DIR/$AGENT_PYTHON_BIN" --print-python)"
# 命令 id 直达形态（agent_python 注册表消费，替代已删除的 cmd 壳路径）。
CMD_AGENT="$ROOT_DIR/$AGENT_PYTHON_BIN agent"
CMD_LEARNING="$ROOT_DIR/$AGENT_PYTHON_BIN sn-learning"
CMD_FINALIZE="$ROOT_DIR/$AGENT_PYTHON_BIN sn-finalize"
CMD_RULES="$ROOT_DIR/$AGENT_PYTHON_BIN sn-rules"
CMD_FACT_OWNER="$ROOT_DIR/$AGENT_PYTHON_BIN fact-owner"
CMD_WORKSPACE_PATH="$ROOT_DIR/$AGENT_PYTHON_BIN workspace-path"
CMD_API="$ROOT_DIR/$AGENT_PYTHON_BIN api"
CMD_KB_RUNTIME="$ROOT_DIR/$AGENT_PYTHON_BIN kb-runtime"
CMD_SCHEDULER="$ROOT_DIR/$AGENT_PYTHON_BIN scheduler"
CMD_SCHEDULER_DAEMON="$ROOT_DIR/$AGENT_PYTHON_BIN scheduler-daemon"
CMD_CONFIG_DOCTOR="$ROOT_DIR/$AGENT_PYTHON_BIN config-doctor"
CMD_CONTENT_RUNTIME="$ROOT_DIR/$AGENT_PYTHON_BIN content-runtime"

check_agent_python_pycache() {
  local actual
  actual="$("$ROOT_DIR/$AGENT_PYTHON_BIN" --print-pycache)"
  [ "$actual" = "$ROOT_DIR/.cache/pycache" ]
}

has_dotenv_project() {
  $PYTHON - <<'PY'
from pathlib import Path

path = Path(".env")
if not path.exists():
    raise SystemExit(1)
for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        continue
    if stripped.startswith("export "):
        stripped = stripped[len("export "):].lstrip()
    name, sep, value = stripped.partition("=")
    if sep and name.strip() == "WB_PROJECT" and value.strip():
        raise SystemExit(0)
raise SystemExit(1)
PY
}

# Invoked indirectly through check/eval.
# shellcheck disable=SC2329
commit_targets_current_repo() {
  local tmp_dir repo nested target_repo output status
  tmp_dir="$(mktemp -d)" || return 1
  repo="$tmp_dir/repo"
  nested="$repo/nested/path"
  status=0

  git init -q "$repo" || status=$?
  if [ "$status" -eq 0 ]; then
    mkdir -p "$nested" || status=$?
  fi
  if [ "$status" -eq 0 ]; then
    target_repo="$(git -C "$nested" rev-parse --show-toplevel)" || status=$?
  fi
  if [ "$status" -eq 0 ]; then
    output="$(cd "$nested" && "$ROOT_DIR/$EXTERNAL_BIN_DIR/commit" --print-command)" || status=$?
  fi
  if [ "$status" -eq 0 ]; then
    COMMIT_PREVIEW="$output" "$PYTHON" - "$target_repo" <<'COMMIT_PROBE' || status=$?
import os
import shlex
import sys

command = shlex.split(os.environ["COMMIT_PREVIEW"])
assert command[1] == "codex" and "exec" in command
assert command[command.index("--cd") + 1] == sys.argv[1]
assert command[-1] == "-"
COMMIT_PROBE
  fi
  if [ "$status" -eq 0 ] && (cd "$tmp_dir" && "$ROOT_DIR/$EXTERNAL_BIN_DIR/commit" --dry-run >/dev/null 2>&1); then
    status=1
  fi

  rm -rf "$tmp_dir"
  return "$status"
}

prepare_sn_cli_native_mock_home() {
  local temp_home="$1"
  local mock_bin="$temp_home/codex"
  mkdir -p "$temp_home/configs" || return 1
  cat >"$mock_bin" <<'SH'
#!/bin/sh
cat >/dev/null
printf '%s\n' "$SN_TEST_REPLY"
SH
  chmod +x "$mock_bin" || return 1
  MOCK_BIN="$mock_bin" $PYTHON - <<'PY' >"$temp_home/configs/native-mock.json"
import json
import os

print(json.dumps({
    "type": "cli",
    "command": os.environ["MOCK_BIN"],
    "env": {"SN_TEST_REPLY": "native mock ok"},
    "args": [],
}))
PY
}

sn_cli_native_mock_validate() {
  local temp_home status
  temp_home="$(mktemp -d)" || return 1
  status=0
  prepare_sn_cli_native_mock_home "$temp_home" || status=$?
  if [ "$status" -eq 0 ]; then
    SN_CLI_HOME="$temp_home" "$SN_CLI" profile check native-mock >/dev/null || status=$?
  fi
  rm -rf "$temp_home"
  return "$status"
}

sn_cli_primary_surfaces_probe() {
  local temp_home status
  temp_home="$(mktemp -d)" || return 1
  status=0
  SN_CLI_HOME="$temp_home" SN_CLI_BIN="$SN_CLI" \
    PYTHONPATH="$APP_PYTHONPATH" $PYTHON - <<'PY' || status=$?
from apps.workspace.sn_cli import SnCLIClient
from apps.workspace.sn_cli import PRIMARY_ENTRYPOINTS

status = SnCLIClient().interface_status(refresh=True)
entrypoints = status.get("entrypoints") or {}
missing = [
    name
    for name in PRIMARY_ENTRYPOINTS
    if not bool((entrypoints.get(name) or {}).get("available"))
]
assert status.get("available") is True, status
assert not missing, {"missing_primary_entrypoints": missing, "status": status}
PY
  rm -rf "$temp_home"
  return "$status"
}

sn_cli_workbench_smoke() {
  local temp_home status
  temp_home="$(mktemp -d)" || return 1
  status=0
  prepare_sn_cli_native_mock_home "$temp_home" || status=$?
  if [ "$status" -eq 0 ]; then
    SN_CLI_HOME="$temp_home" SN_CLI_BIN="$SN_CLI" PYTHONPATH="$APP_PYTHONPATH" $PYTHON - <<'PY' || status=$?
from apps.workspace.sn_cli import SnCLIClient

client = SnCLIClient()
interface = client.interface_status(refresh=True)
assert interface["ok"] is True, interface
preview = client.command_preview("native-mock")
assert preview.get("id") == "native-mock" and preview.get("kind") == "cli", preview
validation = client.validate_config(profile_id="native-mock")
assert validation.get("profile") == "native-mock", validation
assert validation.get("ready_for_web") is True, validation
PY
  fi
  rm -rf "$temp_home"
  return "$status"
}

check() {
  local name="$1"
  local cmd="$2"
  if ( eval "$cmd" ) &>/dev/null; then
    echo "  ✓ $name"
    PASS=$((PASS+1))
  else
    echo "  ✗ $name"
    FAIL=$((FAIL+1))
  fi
}

warn_check() {
  local name="$1"
  local cmd="$2"
  if ( eval "$cmd" ) &>/dev/null; then
    echo "  ✓ $name"
    PASS=$((PASS+1))
  else
    echo "  ! $name"
    WARN=$((WARN+1))
  fi
}

check_agent_python_manager_entries() {
  "$PYTHON" - <<'PY'
import shlex
from pathlib import Path
from apps.workspace.config_store import load_machine_section
from apps.workspace.cli.validate_entry_surface import load_registry

data = load_machine_section("managers", "managers")
commands, _errors = load_registry()
used = set()
for manager in data.values():
    for key in ("entrypoint", "readback_command"):
        value = str(manager.get(key) or "")
        if not value.startswith(".bin/agent_python "):
            continue
        parts = shlex.split(value)
        if len(parts) >= 2:
            head = parts[1]
            # -m 直达形式跳过注册表；其余首个 token 必须是已注册命令 id。
            used.add(None if head == "-m" else head)
used.discard(None)
missing = sorted(command for command in used if command not in commands)
assert not missing, missing
PY
}

echo "=== Agent 启动自检（${MODE}）==="
echo ""

echo "[基础环境]"
check "Python 3.11+" "$PYTHON -c 'import sys; assert sys.version_info >= (3,11)'"

echo ""
echo "[项目文件]"
check "AGENTS.md 存在" "test -f AGENTS.md"
check "README.md 存在" "test -f README.md"
check "Makefile 存在" "test -f Makefile"
check "共享 YAML 配置存在" "test -f apps/workspace/conf/workspace.yaml && test -f apps/workspace/conf/managers.yaml && test -f apps/agent/conf/runtime.yaml && test -f apps/agent/conf/validation-selection.yaml && test -f configs/skills.yaml && test -f apps/agent/conf/schemas/portable-skill-stages.schema.json"
check "Portable Skill Stage contracts 通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent.portable_stages validate"
check "项目 YAML 配置存在" "test -f configs/projects/global.yaml"
check "portable Stage 与 execution request schemas 存在" "test -f apps/agent/conf/schemas/portable-skill-stages.schema.json && test -f skills/internal/sn-subagent/schemas/delegation-request.schema.json && test -f skills/internal/sn-model/schemas/model-execution-request.schema.json"
check "Portable Skill validation 与 release schemas 存在" "test -f skills/internal/sn-create-skill/schemas/skill-validation-result.schema.json && test -f skills/internal/sn-create-skill/schemas/skill-release.schema.json"
check "validation selection schema 存在" "test -f apps/agent/conf/schemas/validation-selection.schema.json"
check "apps.workspace 底座包存在" "test -f apps/workspace/__init__.py && test -f apps/workspace/paths.py && test -f apps/workspace/cli/validate_root_layout.py"
check "rules/core-routing.md 存在" "test -f rules/core-routing.md"
check "rules/core-safety.md 存在" "test -f rules/core-safety.md"
check "asset index 最新" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent.skill_index --check"
check "asset doctor lint 无 ERROR" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent.skill_doctor lint"
check "确定性 skill 路由配置通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent skills route --check"
check "skill execution policy 通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent.skill_execution validate"
check "validation selection contract 通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent.validation_selector validate --json"
check "路由评测集与确定性基线通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent skills evaluate --fixture"
check "Skill Scope、dependency 与 Host projection 可校验" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent.skill_governance doctor"
check "agent 命令 id 直达可执行" "\$CMD_AGENT --help >/dev/null"
check "sn-learning 命令 id 直达可执行" "\$CMD_LEARNING --help >/dev/null"
check "sn-finalize 命令 id 直达可执行" "\$CMD_FINALIZE --help >/dev/null"
check "sn-rules 命令 id 直达可执行" "\$CMD_RULES --help >/dev/null"
check "task history 说明存在" "test -f history/README.md"
check "fact-owner 命令 id 直达可执行" "\$CMD_FACT_OWNER --help >/dev/null"
check "workspace-path 命令 id 直达可执行" "\$CMD_WORKSPACE_PATH --help >/dev/null"
check "scheduler 命令 id 直达可执行" "\$CMD_SCHEDULER --help >/dev/null"
check "bootstrap script 存在" "test -f \$BOOTSTRAP_SCRIPT"
check "agent_python 统一入口存在" "test -x \"$ROOT_DIR/$AGENT_PYTHON_BIN\""
check "commit 外部命令存在" "test -x \"$EXTERNAL_BIN_DIR/commit\""
check "sn-cli 可执行" "command -v \$SN_CLI"
check "领域 app.json 存在" "test -f apps/api/app.json && test -f apps/content/app.json && test -f apps/knowledge/app.json && test -f apps/schedule/app.json && test -f apps/workspace/app.json && test -f ui/app.json && test -f apps/agent/app.json"
check "scheduler 集中配置存在" "test -f \$SCHEDULER_GLOBAL_CONFIG && test -f configs/projects/global.yaml"
check "root layout 配置门禁通过" "$PYTHON -m apps.workspace.cli.validate_root_layout"
check "入口面与依赖方向 lint（strict 模式）" "$PYTHON -m apps.workspace.cli.validate_entry_surface --strict-entry --strict-dependencies --strict-projects"

echo ""
echo "[脚本语法]"
check "wb 包语法正常" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m compileall -q wb"
check "API 测试语法正常" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m compileall -q apps/api/tests"
check "run journal 自测通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m unittest apps.agent.tests.test_run_journal"
check "sn-finalize 状态机单测通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m unittest apps.agent.tests.test_finalize"
check "sn-rules manager 单测通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m unittest apps.agent.tests.test_rules_manager"
check "Skill control plane、Scope/Projection、portable Stage、wb-repo、模型分发、validation selector、skill 生命周期与路由契约单测通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m unittest apps.agent.tests.test_skill_control_plane apps.agent.tests.test_skill_governance apps.agent.tests.test_portable_stages apps.agent.tests.test_skill_execution apps.agent.tests.test_wb_model_dispatch apps.agent.tests.test_validation_selector apps.agent.tests.test_skill_router apps.agent.tests.test_skill_routing_regression apps.agent.tests.test_skill_routing_evaluate apps.agent.tests.test_wb_create_skill_scaffold apps.agent.tests.test_wb_repo_adapter && PYTHONPATH='' $PYTHON -m unittest discover -s skills/public/wb-repo/tests -p 'test_*.py' && PYTHONPATH='' $PYTHON -m unittest discover -s skills/internal/sn-create-skill/tests -p 'test_*.py'"
check "workspace 域实现语法正常" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m compileall -q apps/workspace apps/schedule apps/knowledge apps/agent apps/api apps/content"
check "scheduler 测试语法正常" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m compileall -q apps/schedule/tests"
check "bootstrap script 语法正常" "bash -n \$BOOTSTRAP_SCRIPT"
check "bootstrap 默认锁定 Runtime 提交" "env -u SN_RUNTIME_DIR -u SN_RUNTIME_REF bash \$BOOTSTRAP_SCRIPT --skip-brew --skip-python --skip-node --skip-env --skip-smoke --dry-run 2>&1 | rg 'official source ref=[0-9a-f]{40} '"
check "bootstrap 本地 Runtime 覆盖 dry-run 正常" "SN_RUNTIME_DIR=/tmp/sn-runtime-source bash \$BOOTSTRAP_SCRIPT --skip-brew --skip-python --skip-node --skip-env --skip-smoke --dry-run 2>&1 | rg 'local source /tmp/sn-runtime-source'"
check "agent_python shell 语法正常" "bash -n \"$ROOT_DIR/$AGENT_PYTHON_BIN\""
check "commit 外部命令语法正常" "bash -n \"$EXTERNAL_BIN_DIR/commit\""
check "agent scaffold 实现语法正常" "$PYTHON -m py_compile apps/agent/scaffold_skill.py"
check "FastAPI 工作台语法正常" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m compileall -q apps/api"
check "Web 工作台配置存在" "test -f ui/package.json && test -f ui/src/App.tsx"
if [ -d ui/node_modules ]; then
  check "Web 工作台 typecheck" "cd ui && npm run typecheck"
  check "Web 工作台 build" "cd ui && npm run build"
else
  check "Web 依赖未安装时跳过构建" "test -f ui/package.json"
fi

echo ""
echo "[配置格式]"
check "领域 app.json 可解析" "$PYTHON -c 'import json; [json.load(open(p)) for p in [\"apps/api/app.json\", \"apps/content/app.json\", \"apps/knowledge/app.json\", \"apps/schedule/app.json\", \"apps/workspace/app.json\", \"ui/app.json\", \"apps/agent/app.json\"]]'"
check "scheduler 分层配置和机器绑定可解析" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -c 'from apps.schedule.config import SchedulerConfig; from apps.schedule.registry import active_project_ids, validate_jobs; c=SchedulerConfig.load(); errors,_=validate_jobs(c); assert {job[\"id\"] for job in c.jobs} == {\"weekly-governance-job\", \"weekly-learning-job\"} and active_project_ids(c) == set() and not errors'"
check "agent catalog.json 可解析" "$PYTHON -c 'import json; json.load(open(\"apps/agent/conf/catalog.json\"))'"
check "model-tests example 可解析" "$PYTHON -c 'import json; json.load(open(\"apps/api/conf/model-tests.example.json\"))'"
check "人维护 YAML 配置可解析" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -c 'from pathlib import Path; from apps.workspace.config_layers import load_document; [load_document(p) for p in Path(\"configs\").glob(\"*.yaml\")]; [load_document(p) for p in Path(\"configs/projects\").glob(\"*.yaml\")]'"
check "learning asset matrix 可解析" "$PYTHON -c 'import json; json.load(open(\"rules/learning-asset-matrix.json\"))'"
check "apps/agent/conf/runtime.yaml 可解析" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -c 'from apps.workspace.config_store import load_machine_config; data=load_machine_config(\"runtime\").data; expected={\"exec\", \"call\", \"profile\", \"session\", \"job\", \"server\"}; assert expected == set(data[\"primary_entrypoints\"]) and expected == set(data[\"probe_operations\"])'"
check "workspace path 配置可解析" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -c 'from apps.workspace.config_store import load_machine_config; data=load_machine_config(\"workspace\").data; assert data[\"paths\"] and data[\"lint\"]'"
check "配置分层、env 目录和敏感字段通过" "PYTHONPATH=\$APP_PYTHONPATH \$CMD_CONFIG_DOCTOR --json >/dev/null"
check "配置分层合并与目录负向门禁通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m unittest apps.workspace.tests.test_config_layers apps.workspace.tests.test_configuration"
check "项目 scope registry 通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.project_scope doctor --json"
check "skill access 配置通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.write_policy doctor --json"
check "skill owner 与 manager 数据通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.fact_owner doctor --json"
check "runs journal 最新事件正向一致" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.run_journal doctor --json"
check "workspace path registry 通过" "PYTHONPATH=\$APP_PYTHONPATH \$CMD_WORKSPACE_PATH doctor --json"
check "workspace path 直写 lint 无新增绕过" "PYTHONPATH=\$APP_PYTHONPATH \$CMD_WORKSPACE_PATH lint --json"
check "skill access 是唯一目录源" "test -z \"$(find skills -name scope.yaml -print -quit)\" && test ! -e apps/workspace/conf/ownership.yaml"
check "skill owner 均有 manager" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -c 'from apps.workspace.config_store import load_machine_section; from apps.workspace.skill_access import policies; managers=load_machine_section(\"managers\", \"managers\"); missing=sorted({p.owner for p in policies().values()}-set(managers)); assert not missing, missing'"
check "manager 的 agent_python 命令 id 均已注册" "check_agent_python_manager_entries"
check "claude settings example 可解析" "$PYTHON -c 'import json; json.load(open(\"apps/agent/conf/tools/claude-settings.example.json\"))'"
check "scheduler launchd 模板可解析" "plutil -lint apps/schedule/conf/launchd.plist.template"

echo ""
echo "[工作目录]"
check "根 sessions 目录无残留" "test ! -e sessions"
check "根 workspace 目录无残留" "test ! -e workspace"

echo ""
echo "[content-runtime CLI]"
check "content-runtime --help 可执行" "\$CMD_CONTENT_RUNTIME --help"
check "content-runtime text draft --help 可执行" "\$CMD_CONTENT_RUNTIME text draft --help"
check "content-runtime plan build --help 可执行" "\$CMD_CONTENT_RUNTIME plan build --help"
check "content-runtime module --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.content.content_runtime --help"
check "agent --help 可执行" "\$CMD_AGENT --help"
check "agent finalize --help 可执行" "\$CMD_FINALIZE --help"
check "agent finalize task history doctor 通过" "\$CMD_FINALIZE doctor"
check "agent rules --help 可执行" "\$CMD_RULES --help"
check "agent rules doctor 通过" "\$CMD_RULES doctor --json"
check "task history 只保留 Git 快照且运行锁位于 runs" "! git check-ignore -q history/tasks/probe.json && ! git check-ignore -q history/README.md && git check-ignore -q runs/global/wb-finalize/state/probe && ! test -d history/state"
check "agent context project-summary 可执行" "\$CMD_AGENT context project-summary --question smoke --max-context-bytes 8000 --json"
check "agent tools doctor 可执行" "\$CMD_AGENT tools doctor --json"
check "agent tools schemas 可执行" "\$CMD_AGENT tools schemas --json"
check "agent skills doctor --help 可执行" "\$CMD_AGENT skills doctor --help"
check "agent_python root 可读取" "\"$ROOT_DIR/$AGENT_PYTHON_BIN\" --print-root"
check "agent_python venv python 可读取" "\"$ROOT_DIR/$AGENT_PYTHON_BIN\" --print-python"
check "agent_python 依赖 hash 门禁可诊断" "\"$ROOT_DIR/$AGENT_PYTHON_BIN\" doctor"
check "agent_python pycache 指向 WB_ROOT cache" "check_agent_python_pycache"
check "agent-run 过渡委托已退役" "! test -e scripts/agent-run"
check "python 透传 id 已退役" "! \"\$ROOT_DIR/\$AGENT_PYTHON_BIN\" python -c 'pass'"
check "commit --help 可执行" "\"$EXTERNAL_BIN_DIR/commit\" --help"
check "commit 当前仓库解析正确" "commit_targets_current_repo"
check "PATH 命令面可解析 commit" "PATH=\"$ROOT_DIR/$EXTERNAL_BIN_DIR:\$PATH\" command -v commit"
check "agent learning 当前候选可读取" "\$CMD_LEARNING check"
check "agent learning 项目 status 可执行" "\$CMD_LEARNING --project global status"
check "agent learning 新建候选帮助可执行" "\$CMD_LEARNING new-candidate --help"
check "agent learning 解决候选帮助可执行" "\$CMD_LEARNING resolve --help"
check "agent learning task review 可执行" "\$CMD_LEARNING task-review --days 30"
check "fact-owner --help 可执行" "\$CMD_FACT_OWNER --help"
check "workspace-path --help 可执行" "\$CMD_WORKSPACE_PATH --help"
check "workspace-path resolve global 可执行" "\$CMD_WORKSPACE_PATH resolve --owner api --json | rg '\"path\": \"runs/global/api\"'"
check "workspace-path resolve project 可执行" "\$CMD_WORKSPACE_PATH resolve --owner knowledge --project global --leaf processed --json | rg '\"path\": \"runs/global/knowledge/processed\"'"
check "fact-owner resolve 项目 knowledge 可执行" "\$CMD_FACT_OWNER resolve --project global --path knowledge/index --json | rg '\"owner_id\": \"knowledge\"'"
check "fact-owner resolve 返回 manager_id" "\$CMD_FACT_OWNER resolve --project global --path knowledge/index --json | rg '\"manager_id\": \"knowledge\"'"
check "fact-owner 未配置路径不匹配" "\$CMD_FACT_OWNER resolve --project global --path workspace/global/kb --json | $PYTHON -c 'import json, sys; data=json.load(sys.stdin); assert data.get(\"ok\") is False'"
check "workbench service --help 可执行" "\$CMD_API --help"
check "workbench service list 可执行" "\$CMD_API list"
check "make help 可执行" "make help"
check "make status 可执行" "make status"
check "FastAPI app 可导入" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -c 'mod=__import__(\"apps.api.main\", fromlist=[\"app\"]); assert mod.app.title'"
check "workbench_smoke --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.cli.workbench_smoke --help"
check "model_backend_smoke --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.cli.model_backend_smoke --help"
check "model_backend_smoke --list 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.cli.model_backend_smoke --list"
check "agent skill doctor --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.agent.skill_doctor --help"
echo ""
echo "[kb-runtime]"
check "kb-runtime --help 可执行" "\$CMD_KB_RUNTIME --help"
check "kb-runtime 默认 global 可解析" "\$CMD_KB_RUNTIME status --json | rg '\"global\"'"
check "kb-runtime 项目 status 可执行" "\$CMD_KB_RUNTIME --project global status --json"
check "kb-runtime cwd 推断可执行" "cd documents && \$CMD_KB_RUNTIME status --json | rg '\"project_id\": \"global\"'"
check "kb-runtime cwd 优先于 producer WB_PROJECT" "cd documents && WB_PROJECT=unknown-project \$CMD_KB_RUNTIME status --json | rg '\"project_id\": \"global\"'"
check "kb-runtime 显式 project 可解析" "\$CMD_KB_RUNTIME --project global status --json | rg '\"project_id\": \"global\"'"
check "kb-runtime 根 producer WB_PROJECT 可执行" "WB_PROJECT=global \$CMD_KB_RUNTIME status --json | rg '\"project_id\": \"global\"'"
check "kb-runtime 全项目 status 可执行" "\$CMD_KB_RUNTIME --project all status --json"
check "知识索引写入需显式授权" "\$CMD_KB_RUNTIME index --rebuild all --source mirror 2>&1 | rg 'write command requires --allow-write'"
warn_check "kb-runtime 当前 source drift 可诊断" "\$CMD_KB_RUNTIME --project global doctor --json"
check "kb-runtime doctor models 可读取" "\$CMD_KB_RUNTIME --project global doctor --models --json | $PYTHON -c 'import json,sys; data=json.load(sys.stdin); status=data.get(\"model_status\") or {}; assert status.get(\"models\") and status.get(\"runtime\")'"
check "kb-runtime process --help 可执行" "\$CMD_KB_RUNTIME process --help"
check "kb-runtime search --help 可执行" "\$CMD_KB_RUNTIME search --help"
check "kb-runtime related --help 可执行" "\$CMD_KB_RUNTIME related --help"
check "kb-runtime module --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.knowledge.cli --help"

echo ""


echo ""
echo "[scheduler]"
check "scheduler control --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.schedule.cli --help"
check "scheduler control list 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.schedule.cli list --json"
check "scheduler active_projects 启用已登记项目" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.schedule.cli list --json | $PYTHON -c 'import json, sys; data=json.load(sys.stdin); ids={item[\"id\"] for item in data[\"jobs\"]}; assert set(data[\"active_projects\"]) == set() and ids == {\"weekly-governance-job\", \"weekly-learning-job\"}'"
check "scheduler 全项目任务可查看" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.schedule.cli list --all-projects --json | $PYTHON -c 'import json, sys; data=json.load(sys.stdin); ids={item[\"id\"] for item in data[\"jobs\"]}; assert ids == {\"weekly-governance-job\", \"weekly-learning-job\"}'"
check "scheduler runner --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.schedule.runner --help"
check "scheduler daemon --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH \$CMD_SCHEDULER_DAEMON --help"
check "task service --help 可执行" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.task.service --help"
check "scheduler 单测通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m unittest discover -s apps/schedule/tests -v"

echo ""
echo "[sn-cli]"
check "sn-cli 当前 primary execution surfaces 可探测" "sn_cli_primary_surfaces_probe"
warn_check "sn-cli profiles 二级接口可读取" "\$SN_CLI --json profile list"
warn_check "sn-cli native-mock 二级检查可用" "sn_cli_native_mock_validate"
warn_check "sn-cli 默认 Profile 二级检查可用" "\$SN_CLI --json profile check cx-deep"
warn_check "sn-cli 默认 Profile 二级详情可读" "\$SN_CLI --json profile show cx-deep | $PYTHON -c 'import json,sys; data=json.load(sys.stdin); assert data.get(\"ok\") is True and data.get(\"id\") == \"cx-deep\"'"
check "Workbench sn-cli client 单测通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m unittest apps.api.tests.test_sn_cli_client apps.api.tests.test_runtime_interface apps.api.tests.test_session_context apps.api.tests.test_workbench_agent_api"
warn_check "Workbench sn-cli 可选二级接口集成通过" "sn_cli_workbench_smoke"

if [ "$MODE" = "e2e" ]; then
  echo ""
  echo "[外部依赖]"
  check "ffmpeg 可用" "ffmpeg -version"
  check "codex CLI 可执行" "command -v codex"
  check "lancedb 已安装" "$PYTHON -c 'import lancedb'"
  check "sentence-transformers 已安装" "$PYTHON -c 'import sentence_transformers'"
  check "jieba 已安装" "$PYTHON -c 'import jieba'"
  check "rank-bm25 已安装" "$PYTHON -c 'import rank_bm25'"
  check "apscheduler 已安装" "$PYTHON -c 'import apscheduler'"
  check "pillow 已安装" "$PYTHON -c 'import PIL'"

  echo ""
  echo "[KB 层]"
  check "LanceDB index/vector 可访问" "$PYTHON -c 'import lancedb; lancedb.connect(\"knowledge/index/vector\")'"

  echo ""
  echo "[运营闭环 smoke]"
  check "最小文本运营闭环通过" "PYTHONPATH=\$APP_PYTHONPATH $PYTHON -m apps.workspace.cli.workbench_smoke --quiet"
fi

echo ""
echo "[收尾检查]"
check "repo 内未生成新的 __pycache__" "! has_repo_pycache_outside_root_cache"

echo ""
echo "=== 结果：${PASS} 通过 / ${WARN} 警告 / ${FAIL} 失败 ==="
if [ "$FAIL" -gt 0 ]; then
  echo "请修复上述失败项后重新运行"
  exit 1
else
  if [ "$WARN" -gt 0 ]; then
    echo "阻断项通过，存在非阻断 warning"
  else
    echo "全部通过，Agent 可以启动"
  fi
  exit 0
fi
