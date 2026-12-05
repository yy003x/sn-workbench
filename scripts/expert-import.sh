#!/bin/sh
set -eu
workbench_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
exec "$workbench_dir/.bin/agent_python" -m apps.api.expert_import "$@"
