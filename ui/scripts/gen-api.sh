#!/bin/sh
set -eu
ui_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
schema_dir=$(mktemp -d)
trap 'rm -rf -- "$schema_dir"' EXIT
cd "$ui_dir"
../.bin/agent_python api-openapi > "$schema_dir/openapi.json"
node_modules/.bin/openapi-typescript "$schema_dir/openapi.json" --default-non-nullable false -o src/api.generated.ts
