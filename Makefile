.PHONY: init init-data restore-data backup-data backup-secrets sync resolve-external-subscriptions start restart stop logs build test lint format typecheck clean \
        init-local run-local stop-local logs-local

COMPOSE ?= docker compose
ENV_FILE ?= .env
BACKUP ?=
DRY_RUN ?=
SYNC_FLAGS := $(if $(DRY_RUN),--dry-run,)
COMPOSE_CMD = $(COMPOSE) --env-file "$(ENV_FILE)"
COMPOSE_RUN = VPN_ENV_FILE="$(ENV_FILE)" $(COMPOSE_CMD)
PREPARE_DATA = sh scripts/prepare-data.sh
CONTAINER_DATA_FILE := /app/data/latest.json

init: $(ENV_FILE) init-data

$(ENV_FILE):
	umask 077 && token=$$(openssl rand -hex 8) && sed "s|^BACKUP_HTTP_TOKEN=.*|BACKUP_HTTP_TOKEN=\"$$token\"|" .env.sample > "$(ENV_FILE)"

init-data: $(ENV_FILE)
	VPN_ENV_FILE="$(ENV_FILE)" $(PREPARE_DATA) init $(COMPOSE_CMD)

restore-data: $(ENV_FILE)
	test -r "$(BACKUP)" || (echo "Usage: make restore-data BACKUP=/path/to/data.tar.gz or BACKUP=/path/to/data.json" && exit 2)
	VPN_ENV_FILE="$(ENV_FILE)" $(PREPARE_DATA) restore $(COMPOSE_CMD)
	$(COMPOSE_RUN) run --rm --build -T dev python -m vpn_control_plane.backup restore --data-file "$(CONTAINER_DATA_FILE)" $(if $(filter %.json,$(BACKUP)),--raw-json,) < "$(BACKUP)"

backup-data: $(ENV_FILE) init-data
	mkdir -p backups
	$(COMPOSE_RUN) run --rm --build dev python -m vpn_control_plane.backup data --data-file "$(CONTAINER_DATA_FILE)" --output /app/backups/data-$$(date +%Y%m%d-%H%M%S).tar.gz

backup-secrets: $(ENV_FILE)
	mkdir -p backups
	$(COMPOSE_RUN) run --rm --build dev python -m vpn_control_plane.backup secrets --env-file /app/.env --output /app/backups/env.encrypted

sync: $(ENV_FILE) init-data
	$(COMPOSE_RUN) run --rm --build dev python -m vpn_control_plane.sync --data-file "$(CONTAINER_DATA_FILE)" $(SYNC_FLAGS)

resolve-external-subscriptions: $(ENV_FILE) init-data
	$(COMPOSE_RUN) run --rm --build dev python -m vpn_control_plane.external_subscriptions --data-file "$(CONTAINER_DATA_FILE)"

start: init
	$(COMPOSE_RUN) up -d --build app nginx

build:
	$(COMPOSE_RUN) build app nginx

stop:
	$(COMPOSE_RUN) down

restart: stop
	$(MAKE) start

logs:
	$(COMPOSE_RUN) logs -f -t app nginx

test:
	$(COMPOSE_RUN) run --rm --build dev pytest

lint:
	$(COMPOSE_RUN) run --rm --build dev ruff check src tests

format:
	$(COMPOSE_RUN) run --rm --build dev ruff format src tests

typecheck:
	$(COMPOSE_RUN) run --rm --build dev mypy

clean:
	$(COMPOSE_RUN) down --remove-orphans
	rm -rf .pytest_cache .ruff_cache .mypy_cache htmlcov .coverage dist build *.egg-info

# ── Local dev stack ───────────────────────────────────────────────────────────
LOCAL_COMPOSE_FILE := local/docker-compose.local.yml
LOCAL_ENV_FILE := .env.local
LOCAL_DATA_COMPOSE = $(COMPOSE) --env-file .env.sample --env-file "$(LOCAL_ENV_FILE)"
LOCAL_PREPARE_DATA = VPN_ENV_FILE="$(LOCAL_ENV_FILE)" VPN_HOST_DATA_DIR=./local/data $(PREPARE_DATA)
INIT_ARGS ?=
XUI_VERSION ?=

# First-time setup: create config files from samples, then initialize node DBs.
# Use INIT_ARGS=--restore to re-seed node DBs from local/nodes/<host>/db/backup.db.
init-local: $(LOCAL_ENV_FILE)
	$(LOCAL_PREPARE_DATA) local-init $(LOCAL_DATA_COMPOSE)
	python3 local/init-nodes.py $(INIT_ARGS)

$(LOCAL_ENV_FILE):
	umask 077 && cat local/.env.local.sample > "$(LOCAL_ENV_FILE)"
	@echo ""
	@echo "Created $(LOCAL_ENV_FILE) — fill in VPN_TELEGRAM_BOT_TOKEN and VPN_TELEGRAM_ADMIN_IDS before continuing."
	@echo ""

# Start / restart the local stack (nodes + control plane).
# Patches node DBs with the current apiToken on every run (idempotent).
# First-time setup uses `make init-local`.
# Pass XUI_VERSION=vX.Y.Z to pull a specific 3x-ui image and restart nodes.
run-local:
	@test -f $(LOCAL_ENV_FILE)  || (echo "$(LOCAL_ENV_FILE) not found — run: make init-local" && exit 1)
	$(LOCAL_PREPARE_DATA) local-run $(LOCAL_DATA_COMPOSE)
	$(if $(XUI_VERSION),XUI_IMAGE_TAG=$(XUI_VERSION) )python3 local/init-nodes.py --patch-only
	$(if $(XUI_VERSION),$(COMPOSE) -f $(LOCAL_COMPOSE_FILE) --env-file $(LOCAL_ENV_FILE) pull)
	$(COMPOSE) -f $(LOCAL_COMPOSE_FILE) --env-file $(LOCAL_ENV_FILE) up -d --build $(if $(XUI_VERSION),--force-recreate)

# Stop the local stack.
stop-local:
	$(COMPOSE) -f $(LOCAL_COMPOSE_FILE) down

# Follow logs from all local services. Filter with: make logs-local SVC=app
logs-local:
	$(COMPOSE) -f $(LOCAL_COMPOSE_FILE) logs -f -t $(SVC)
