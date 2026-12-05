#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO=""
MESSAGE_FILE=""
NORMALIZED_FILE=""

usage() {
  cat <<'EOF'
Usage:
  commit-staged-message.sh [--repo DIR] < message.txt

Normalize a compact commit message and create one Git commit. The caller has already authorized
the staged content, so this helper does not run validation, secret scanning, or repository hooks.
EOF
}

die() {
  printf 'commit-staged-message: %s\n' "$*" >&2
  exit 2
}

cleanup() {
  if [[ -n "$MESSAGE_FILE" ]]; then
    rm -f -- "$MESSAGE_FILE"
  fi
  if [[ -n "$NORMALIZED_FILE" ]]; then
    rm -f -- "$NORMALIZED_FILE"
  fi
}
trap cleanup EXIT

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --repo|-C|--cd)
      [[ $# -ge 2 ]] || die "$1 requires a directory"
      REPO="$2"
      shift 2
      ;;
    *)
      die "unknown argument: $1"
      ;;
  esac
done

if [[ -z "$REPO" ]]; then
  REPO="$(git rev-parse --show-toplevel 2>/dev/null)" || die "current directory is not inside a Git repository"
fi
[[ -d "$REPO" ]] || die "repo directory does not exist: $REPO"
REPO="$(cd -- "$REPO" && pwd)"

git -C "$REPO" rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not a Git repository: $REPO"

if git -C "$REPO" diff --cached --quiet --exit-code --; then
  die "there are no staged changes"
else
  status=$?
  [[ "$status" -eq 1 ]] || die "unable to inspect staged changes (exit $status)"
fi

tmp_root="${TMPDIR:-/tmp}"
MESSAGE_FILE="$(mktemp "$tmp_root/wb-git-message.XXXXXX")"
cat >"$MESSAGE_FILE"
[[ -s "$MESSAGE_FILE" ]] || die "commit message is empty"

python_bin="${PYTHON:-python3}"
command -v "$python_bin" >/dev/null 2>&1 || die "Python interpreter not found: $python_bin"

NORMALIZED_FILE="$(mktemp "$tmp_root/wb-git-message-normalized.XXXXXX")"
normalization_notes="$("$python_bin" - "$MESSAGE_FILE" "$NORMALIZED_FILE" <<'PY'
from __future__ import annotations

import re
import sys
from pathlib import Path


source = Path(sys.argv[1])
target = Path(sys.argv[2])
raw = source.read_text(encoding="utf-8")
text = raw.replace("\r\n", "\n").replace("\r", "\n")
notes: set[str] = set()
if text != raw:
    notes.add("normalized line endings")

lines = [line.strip() for line in text.splitlines()]
while lines and not lines[0]:
    lines.pop(0)
    notes.add("removed leading blank lines")
while lines and not lines[-1]:
    lines.pop()
    notes.add("removed trailing blank lines")
if not lines:
    raise SystemExit("commit message is empty")

subject = lines[0]
if not subject:
    raise SystemExit("commit subject is empty")
if not re.fullmatch(
    r"(?:feat|fix|docs|refactor|test|chore|build|ci|perf|style|revert)"
    r"\([A-Za-z0-9._/-]+\): \S.*",
    subject,
):
    raise SystemExit("commit subject must be '<type>(<scope>): <summary>'")
if subject.endswith((".", "。")):
    raise SystemExit("commit subject must not end with a period")

body_lines = lines[1:]
if body_lines and not body_lines[0]:
    # Subject 与 body 之间的一条空行是标准 commit message 结构，不应产生 warning。
    body_lines = body_lines[1:]

body: list[str] = []
for line in body_lines:
    if not line:
        notes.add("removed body blank lines")
        continue
    if re.match(r"^(?:Co-Authored-By|Signed-off-by):", line, flags=re.IGNORECASE):
        notes.add("removed forbidden trailers")
        continue
    if line.startswith("- "):
        item = line[2:].strip()
    elif line.startswith(("* ", "+ ")):
        item = line[2:].strip()
        notes.add("normalized body bullets")
    else:
        item = line
        notes.add("normalized body bullets")
    if item:
        body.append(f"- {item}")

if not 2 <= len(body) <= 5:
    raise SystemExit("commit body must contain 2 to 5 non-empty bullets")

normalized = subject
normalized += "\n\n" + "\n".join(body)
normalized += "\n"
if normalized != raw:
    notes.add("compacted message structure")
target.write_text(normalized, encoding="utf-8")
print(", ".join(sorted(notes)))
PY
)" || die "unable to normalize commit message"
if [[ -n "$normalization_notes" ]]; then
  printf 'commit-staged-message: warning: %s\n' "$normalization_notes" >&2
fi

git -C "$REPO" commit --no-verify -F "$NORMALIZED_FILE"
