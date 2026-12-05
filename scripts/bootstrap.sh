#!/usr/bin/env bash
# Bootstrap a fresh local checkout enough to run the Workbench.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UI_DIR="$ROOT_DIR/ui"
VENV_DIR="$ROOT_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python3"
SN_RUNTIME_DIR="${SN_RUNTIME_DIR:-}"
RUNTIME_V9_REF="ec287078957ae907987b956475d594de1dec69c8"
SN_RUNTIME_REF="${SN_RUNTIME_REF:-$RUNTIME_V9_REF}"
SN_RUNTIME_INSTALLER_URL="https://raw.githubusercontent.com/yy003x/runtime/$RUNTIME_V9_REF/install-source.sh"

START_SERVICES=0
RUN_VALIDATE=0
WITH_FEATURES=0
SKIP_BREW=0
SKIP_RUNTIME=0
SKIP_PYTHON=0
SKIP_NODE=0
SKIP_ENV=0
SKIP_SMOKE=0
DRY_RUN=0

CORE_BREW_PACKAGES=(python@3.13 node go)
FEATURE_BREW_PACKAGES=(tmux ffmpeg)

usage() {
  cat <<'EOF'
Bootstrap a fresh Sinan checkout.

Usage:
  bash scripts/bootstrap.sh [options]

Options:
  --start          Start API and Web after bootstrap with `make start`.
  --validate       Run full quick validation after dependency setup.
  --with-features  Also install optional tmux and ffmpeg packages.
  --runtime-dir    Use an existing local Go Runtime source checkout.
  --skip-brew      Do not install Homebrew packages.
  --skip-runtime   Do not build or install sn-cli from the Go Runtime source.
  --skip-python    Do not create/update .venv or install requirements.txt.
  --skip-node      Do not run npm dependency install under ui/.
  --skip-env       Do not create .env from .env.example.
  --skip-smoke     Skip lightweight import/typecheck/build smoke checks.
  --dry-run        Print planned actions without writing files.
  -h, --help       Show this help.

What this installs by default:
  brew packages: python@3.13 node go
  Agent Runtime: explicit local source, or official source ref -> ~/.sn + ~/.local/bin/sn-cli
  Python deps:   .venv + requirements.txt
  Web deps:      ui/package-lock.json via npm ci

Optional features installed by --with-features:
  brew packages: tmux ffmpeg

Environment:
  SN_RUNTIME_REF  Official source ref; defaults to the pinned contract-v9 revision.
EOF
}

log() {
  printf '%s\n' "$*" >&2
}

die() {
  printf 'bootstrap: %s\n' "$*" >&2
  exit 1
}

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '+'
    printf ' %s' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

run_in_dir() {
  local dir="$1"
  shift
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '+ cd %s &&' "$dir"
    printf ' %s' "$@"
    printf '\n'
    return 0
  fi
  (cd "$dir" && "$@")
}

have_command() {
  command -v "$1" >/dev/null 2>&1
}

require_command() {
  have_command "$1" || die "$1 is required"
}

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --start)
        START_SERVICES=1
        shift
        ;;
      --validate)
        RUN_VALIDATE=1
        shift
        ;;
      --with-features)
        WITH_FEATURES=1
        shift
        ;;
      --runtime-dir)
        [ "$#" -ge 2 ] || die "--runtime-dir requires a value"
        SN_RUNTIME_DIR="$2"
        shift 2
        ;;
      --skip-brew)
        SKIP_BREW=1
        shift
        ;;
      --skip-runtime)
        SKIP_RUNTIME=1
        shift
        ;;
      --skip-python)
        SKIP_PYTHON=1
        shift
        ;;
      --skip-node)
        SKIP_NODE=1
        shift
        ;;
      --skip-env)
        SKIP_ENV=1
        shift
        ;;
      --skip-smoke)
        SKIP_SMOKE=1
        shift
        ;;
      --dry-run)
        DRY_RUN=1
        shift
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        die "unknown option: $1"
        ;;
    esac
  done
}

brew_python() {
  local prefix=""
  if have_command brew; then
    prefix="$(brew --prefix python@3.13 2>/dev/null || true)"
    if [ -n "$prefix" ] && [ -x "$prefix/bin/python3.13" ]; then
      printf '%s\n' "$prefix/bin/python3.13"
      return 0
    fi
  fi
  if have_command python3.13; then
    command -v python3.13
    return 0
  fi
  if have_command python3; then
    command -v python3
    return 0
  fi
  return 1
}

ensure_python_version() {
  local python="$1"
  "$python" - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit(f"Python 3.11+ is required, got {sys.version.split()[0]}")
PY
}

install_brew_packages() {
  if [ "$SKIP_BREW" -eq 1 ]; then
    log "[brew] skipped"
    return 0
  fi
  if ! have_command brew; then
    log "[brew] Homebrew not found; using existing system tools"
    return 0
  fi
  local pkg
  local packages=("${CORE_BREW_PACKAGES[@]}")
  if [ "$WITH_FEATURES" -eq 1 ]; then
    packages+=("${FEATURE_BREW_PACKAGES[@]}")
  fi
  for pkg in "${packages[@]}"; do
    if brew list --versions "$pkg" >/dev/null 2>&1; then
      log "[brew] $pkg already installed"
    else
      log "[brew] installing $pkg"
      run brew install "$pkg"
    fi
  done
}

setup_runtime() {
  if [ "$SKIP_RUNTIME" -eq 1 ]; then
    log "[runtime] skipped"
    return 0
  fi
  local runtime_home="${SN_CLI_HOME:-$HOME/.sn}"
  local install_dir="${SN_CLI_INSTALL_DIR:-${PREFIX:-$HOME/.local}/bin}"
  if [ "$DRY_RUN" -eq 0 ]; then
    require_command go
    require_command make
  fi
  if [ -n "$SN_RUNTIME_DIR" ]; then
    [ "$DRY_RUN" -eq 1 ] || [ -f "$SN_RUNTIME_DIR/Makefile" ] || \
      die "Go Runtime not found at $SN_RUNTIME_DIR"
    log "[runtime] installing sn-cli from local source $SN_RUNTIME_DIR"
    run_in_dir "$SN_RUNTIME_DIR" make install
  elif [ "$DRY_RUN" -eq 1 ]; then
    log "[runtime] would install official source ref=$SN_RUNTIME_REF into $runtime_home/source/sn-runtime"
    printf '+ curl -fsSL %s | bash -s -- --ref %s --home %s --install-dir %s\n' \
      "$SN_RUNTIME_INSTALLER_URL" "$SN_RUNTIME_REF" "$runtime_home" "$install_dir"
  else
    require_command curl
    require_command git
    local installer status
    installer="$(mktemp)"
    status=0
    log "[runtime] installing official source ref=$SN_RUNTIME_REF"
    curl -fsSL "$SN_RUNTIME_INSTALLER_URL" -o "$installer" || status=$?
    if [ "$status" -eq 0 ]; then
      bash "$installer" --ref "$SN_RUNTIME_REF" --home "$runtime_home" --install-dir "$install_dir" || status=$?
    fi
    rm -f "$installer"
    [ "$status" -eq 0 ] || die "official Runtime source installation failed"
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[runtime] would probe sn-cli server health and profile registry"
    return 0
  fi

  export PATH="$install_dir:$PATH"
  local sn_cli
  sn_cli="$(command -v "${SN_CLI_BIN:-sn-cli}" 2>/dev/null || true)"
  if [ -z "$sn_cli" ] && [ -x "$install_dir/sn-cli" ]; then
    sn_cli="$install_dir/sn-cli"
  fi
  if [ -z "$sn_cli" ] && [ -x "$runtime_home/bin/sn-cli" ]; then
    sn_cli="$runtime_home/bin/sn-cli"
  fi
  [ -n "$sn_cli" ] || die "sn-cli was installed but is not executable"

  log "[runtime] checking sn-cli machine contract and public command topics"
  SN_CLI_HOME="$runtime_home" "$sn_cli" --json help | "$(brew_python)" -c '
import json, sys
reply = json.load(sys.stdin)
sys.exit(0 if type(reply.get("schema_version")) is int and reply["schema_version"] == 1
         and type(reply.get("contract_version")) is int and reply["contract_version"] == 9 else 1)
' || die "Workbench requires sn-cli schema_version=1, contract_version=9 (ref $RUNTIME_V9_REF)"
  local surface
  for surface in exec call profile session job server; do
    SN_CLI_HOME="$runtime_home" "$sn_cli" --json help "$surface" >/dev/null || \
      die "sn-cli public command topic is unavailable: $surface"
  done

  log "[runtime] probing installed sn-cli"
  if ! SN_CLI_HOME="$runtime_home" "$sn_cli" --json server status >/dev/null; then
    log "[runtime] warning: sn-cli server status probe failed; continuing"
  fi
  if ! SN_CLI_HOME="$runtime_home" "$sn_cli" --json profile list >/dev/null; then
    log "[runtime] warning: sn-cli profile list probe failed; continuing"
  fi
  export SN_CLI_BIN="$sn_cli"
}

setup_python() {
  if [ "$SKIP_PYTHON" -eq 1 ]; then
    log "[python] skipped"
    return 0
  fi
  local python
  if ! python="$(brew_python)"; then
    if [ "$DRY_RUN" -eq 1 ]; then
      python="python3"
    else
      die "python3 not found; install Python 3.11+ or run without --skip-brew"
    fi
  fi
  if [ "$DRY_RUN" -eq 0 ]; then
    ensure_python_version "$python"
  fi
  if [ ! -x "$VENV_PY" ]; then
    log "[python] creating .venv with $python"
    run "$python" -m venv "$VENV_DIR"
  else
    log "[python] .venv already exists"
  fi
  log "[python] installing requirements.txt"
  run "$ROOT_DIR/.bin/agent_python" doctor --fix
}

setup_node() {
  if [ "$SKIP_NODE" -eq 1 ]; then
    log "[node] skipped"
    return 0
  fi
  if [ "$DRY_RUN" -eq 0 ]; then
    require_command npm
  fi
  if [ -f "$UI_DIR/package-lock.json" ]; then
    log "[node] installing ui dependencies with npm ci"
    run_in_dir "$UI_DIR" npm ci
  else
    log "[node] installing ui dependencies with npm install"
    run_in_dir "$UI_DIR" npm install
  fi
}

setup_env() {
  if [ "$SKIP_ENV" -eq 1 ]; then
    log "[env] skipped"
    return 0
  fi
  if [ -f "$ROOT_DIR/.env" ]; then
    log "[env] .env already exists"
    return 0
  fi
  if [ -f "$ROOT_DIR/.env.example" ]; then
    log "[env] creating .env from .env.example"
    run cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
    log "[env] fill .env with local API keys before using real providers"
  else
    log "[env] .env.example not found; skipping"
  fi
}

run_smoke() {
  if [ "$SKIP_SMOKE" -eq 1 ]; then
    log "[smoke] skipped"
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    if [ "$SKIP_PYTHON" -eq 0 ]; then
      log "[smoke] would check API imports"
      run "$VENV_PY" -c 'import fastapi, uvicorn, pydantic; import apps.api.main'
    fi
    if [ "$SKIP_NODE" -eq 0 ]; then
      log "[smoke] would check Web typecheck/build"
      run_in_dir "$UI_DIR" npm run typecheck
      run_in_dir "$UI_DIR" npm run build
    fi
    return 0
  fi
  if [ -x "$VENV_PY" ]; then
    log "[smoke] checking API imports"
    run "$VENV_PY" -c 'import fastapi, uvicorn, pydantic; import apps.api.main'
  else
    log "[smoke] Python smoke skipped; .venv is not initialized"
  fi
  if [ -d "$UI_DIR/node_modules" ]; then
    log "[smoke] checking Web typecheck/build"
    run_in_dir "$UI_DIR" npm run typecheck
    run_in_dir "$UI_DIR" npm run build
  else
    log "[smoke] Web smoke skipped; ui/node_modules is not initialized"
  fi
}

run_full_validate() {
  if [ "$RUN_VALIDATE" -eq 0 ]; then
    return 0
  fi
  log "[validate] running bash scripts/validate.sh --quick"
  run bash "$ROOT_DIR/scripts/validate.sh" --quick
}

start_services() {
  if [ "$START_SERVICES" -eq 0 ]; then
    return 0
  fi
  log "[service] starting API and Web"
  run_in_dir "$ROOT_DIR" make start
  if [ "$DRY_RUN" -eq 1 ]; then
    return 0
  fi
  log "[service] checking API health and Web index"
  curl -fsS http://127.0.0.1:8765/api/health >/dev/null
  curl -fsS -I http://127.0.0.1:5678/ >/dev/null
  run_in_dir "$ROOT_DIR" make status
}

main() {
  parse_args "$@"
  cd "$ROOT_DIR"
  install_brew_packages
  setup_runtime
  setup_python
  setup_node
  setup_env
  run_smoke
  run_full_validate
  start_services
  log "bootstrap complete"
}

main "$@"
