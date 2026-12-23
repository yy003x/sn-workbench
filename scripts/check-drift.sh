#!/usr/bin/env bash
# 检查提交的 apps/api/openapi.yaml 和 clients/api-client/src/schema.d.ts 是否与代码一致。
# 不一致时运行 make gen，并提交这两个文件。
set -euo pipefail
cd "$(dirname "$0")/.."

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

(cd apps && go run ./cmd/sn-workbench openapi) >"$tmp/openapi.yaml"
clients/openapi-gen/node_modules/.bin/openapi-typescript "$tmp/openapi.yaml" -o "$tmp/schema.d.ts" >/dev/null 2>&1
diff -u apps/api/openapi.yaml "$tmp/openapi.yaml"
diff -u clients/api-client/src/schema.d.ts "$tmp/schema.d.ts"
