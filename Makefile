# sn-workbench 的唯一开发入口。命令清单见 docs/plans/three-layer-rebuild.md §3。

BIN := bin/sn-workbench
VERSION ?= $(shell git describe --always --dirty 2>/dev/null || echo dev)

.DEFAULT_GOAL := help
.PHONY: help setup gen build-agents build-api-client build-clients build test check e2e e2e-web e2e-real e2e-user \
        web-dev start stop restart status logs probe clean

help: ## 列出全部目标及说明
	@awk 'BEGIN {FS = ":.*## "} /^[a-z][a-z0-9-]*:.*## / {printf "  %-14s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## 安装全部依赖：clients、openapi-gen、agents/typescript 的 npm，agents/python 的 uv，Go
	cd clients && npm ci
	cd clients/openapi-gen && npm ci --workspaces=false
	cd agents/typescript && npm ci
	cd agents/python && uv sync --all-packages --locked
	cd apps && go mod download

gen: ## 导出 apps/api/openapi.yaml，生成 clients/api-client/src/schema.d.ts
	mkdir -p apps/api
	cd apps && go run ./cmd/sn-workbench openapi > api/openapi.yaml.tmp && mv api/openapi.yaml.tmp api/openapi.yaml || { rm -f api/openapi.yaml.tmp; exit 1; }
	clients/openapi-gen/node_modules/.bin/openapi-typescript apps/api/openapi.yaml -o clients/api-client/src/schema.d.ts

build-agents: ## 构建执行层的 TypeScript 包
	cd agents/typescript && npm run build --workspaces

build-api-client: ## 构建交互层公共包
	cd clients && npm run build -w @snw/api-client

build-clients: ## 构建交互层的 TypeScript 包（含网页）
	cd clients && npm run build --workspaces

build: build-agents build-clients ## 构建 bin/sn-workbench，内嵌网页
	rm -rf apps/internal/webui/dist && mkdir -p apps/internal/webui && cp -R clients/web/dist apps/internal/webui/dist
	cd apps && go build -tags webembed -trimpath -ldflags "-X main.version=$(VERSION)" -o ../$(BIN) ./cmd/sn-workbench

test: build-agents build-api-client ## 单元测试：go test -race、Vitest、pytest
	cd apps && go test -race ./...
	cd agents/typescript && npm test --workspaces --if-present
	cd agents/python && uv run pytest
	cd clients && npm test --workspaces --if-present

check: ## 格式、静态检查、测试、OpenAPI 一致性、目录规则（scripts/check.sh）
	scripts/check.sh

e2e: build ## 端到端测试：Go e2e，以及 terminal、editor 的 test:e2e（mock 执行器）
	cd apps && go test -tags e2e -count=1 ./e2e/...
	cd clients && npm run test:e2e --workspaces --if-present

e2e-web: build ## 网页冒烟测试（Playwright）
	cd clients && npm run e2e -w @snw/web

e2e-real: build ## 真实执行器冒烟，会产生费用
	cd apps && SNW_E2E_REAL=1 go test -tags e2e -count=1 -run Real ./e2e/...

e2e-user: ## 用户示例：curl 和网页各一次，需要真实服务已在运行
	scripts/user-example.sh
	cd clients && SNW_E2E_USER=1 npm run e2e -w @snw/web -- user-example

web-dev: build-api-client ## 网页开发服务器，127.0.0.1:5679
	cd clients && npm run dev -w @snw/web

start: ## 在后台启动服务（bin/sn-workbench 不存在时先构建）
	@test -x $(BIN) || $(MAKE) build
	$(BIN) start

stop: ## 停止后台服务
	$(BIN) stop

restart: ## 重启后台服务
	$(BIN) restart

status: ## 查看服务状态
	$(BIN) status

logs: ## 查看服务日志的最后 100 行
	$(BIN) logs --lines 100

probe: ## 实测一个执行器：make probe AGENT=<id> ARGS="…"
	uv run --locked --script scripts/probe-agent.py $(AGENT) $(ARGS)

clean: ## 删除构建产物（不删 node_modules 和 .venv）
	rm -rf bin clients/*/dist agents/typescript/*/dist apps/internal/webui/dist
