PYTHON ?= ./.bin/agent_python
HOST ?= 127.0.0.1
API_PORT ?= 8765
WEB_PORT ?= 5678
SN_RUNTIME_DIR ?=
SN_RUNTIME_REF ?=
SERVICE := ./.bin/agent_python api

.PHONY: help init init-features start stop restart status logs stop-all \
	start-api stop-api restart-api status-api logs-api \
	start-web stop-web restart-web status-web logs-web \
	api-start api-stop api-restart api-status api-logs \
	web-start web-stop web-restart web-status web-logs \
	dev build validate skill check clean \
	_skill_apply _skill_check _skill_clean

SKILL_ACTION := $(if $(word 2,$(MAKECMDGOALS)),$(word 2,$(MAKECMDGOALS)),apply)

help:
	@printf '%s\n' \
		'Agent workbench commands:' \
		'  make init         Initialize core dependencies, install sn-cli, and validate' \
		'  make init-features  Initialize core plus optional tmux/ffmpeg features' \
		'  make start        Start managed API and Web services' \
		'  make stop         Stop managed Workbench services' \
		'  make restart      Restart managed API and Web services' \
		'  make status       List managed workbench services' \
		'  make logs         Show API and Web logs' \
		'  make start-api    Restart API singleton only' \
		'  make stop-api     Stop API only' \
		'  make start-web    Restart Web singleton only' \
		'  make stop-web     Stop Web only' \
		'  make build        Build Web assets' \
		'  make validate     Run repository quick validation' \
		'  make skill        Validate Sources, refresh catalogs and governed Host projections' \
		'  make skill check  Validate Source profiles, catalogs, Scope and projections' \
		'  make skill clean  Remove managed Public projections from exact Host surfaces' \
			'' \
			'Overrides: HOST=127.0.0.1 API_PORT=8765 WEB_PORT=5678 PYTHON="./.bin/agent_python"' \
			'           Optional Runtime overrides: SN_RUNTIME_REF=<compatible-ref> SN_RUNTIME_DIR=/path/to/runtime' \
			'Host Skill roots: configs/skills.yaml#control_plane.projections.home_envs (unset envs are skipped)'

init:
	@SN_RUNTIME_DIR="$(SN_RUNTIME_DIR)" SN_RUNTIME_REF="$(SN_RUNTIME_REF)" bash scripts/bootstrap.sh --validate

init-features:
	@SN_RUNTIME_DIR="$(SN_RUNTIME_DIR)" SN_RUNTIME_REF="$(SN_RUNTIME_REF)" bash scripts/bootstrap.sh --with-features --validate

start: start-api start-web

stop:
	@$(SERVICE) stop-all

restart: restart-api restart-web

status:
	@$(SERVICE) list

logs:
	@$(SERVICE) logs --port $(API_PORT) || true
	@$(SERVICE) web-logs --port $(WEB_PORT) || true

stop-all: stop

start-api:
	@AGENT_WORKBENCH_WEB_PORT=$(WEB_PORT) $(SERVICE) start --host $(HOST) --port $(API_PORT)

stop-api:
	@$(SERVICE) stop --port $(API_PORT)

restart-api:
	@AGENT_WORKBENCH_WEB_PORT=$(WEB_PORT) $(SERVICE) restart --host $(HOST) --port $(API_PORT)

status-api:
	@$(SERVICE) status --host $(HOST) --port $(API_PORT)

logs-api:
	@$(SERVICE) logs --port $(API_PORT)

start-web:
	@AGENT_WORKBENCH_API_PORT=$(API_PORT) $(SERVICE) web-start --host $(HOST) --port $(WEB_PORT)

stop-web:
	@$(SERVICE) web-stop --port $(WEB_PORT)

restart-web:
	@AGENT_WORKBENCH_API_PORT=$(API_PORT) $(SERVICE) web-restart --host $(HOST) --port $(WEB_PORT)

status-web:
	@$(SERVICE) web-status --host $(HOST) --port $(WEB_PORT)

logs-web:
	@$(SERVICE) web-logs --port $(WEB_PORT)

api-start: start-api
api-stop: stop-api
api-restart: restart-api
api-status: status-api
api-logs: logs-api

web-start: start-web
web-stop: stop-web
web-restart: restart-web
web-status: status-web
web-logs: logs-web

dev: start
	@printf 'API: http://$(HOST):$(API_PORT)\nWeb: http://$(HOST):$(WEB_PORT)\n'

build:
	@cd ui && npm run build

validate:
	@bash scripts/validate.sh --quick

skill:
	+@$(MAKE) --no-print-directory _skill_$(SKILL_ACTION)

_skill_apply:
	@.bin/agent_python -m apps.agent.skill_doctor profiles
	@.bin/agent_python -m apps.agent.skill_control_plane generate
	@.bin/agent_python -m apps.agent.skill_index
	@.bin/agent_python -m skills.internal.sn-chat.scripts.refresh
	@.bin/agent_python skill-governance sync

_skill_check:
	@.bin/agent_python -m apps.agent.skill_doctor profiles
	@.bin/agent_python -m apps.agent.skill_control_plane check-generated
	@.bin/agent_python -m apps.agent.skill_index --check
	@.bin/agent_python -m skills.internal.sn-chat.scripts.refresh --check
	@.bin/agent_python -m apps.agent.skill_router --check
	@.bin/agent_python skill-governance doctor

_skill_clean:
	@.bin/agent_python skill-governance clean

check clean:
	@if [ "$(firstword $(MAKECMDGOALS))" != "skill" ]; then \
		printf '请使用 make skill %s\n' "$@" >&2; \
		exit 2; \
	fi
