.PHONY: db-new db-status db-migrate init init-data restore-data backup-data backup-secrets service-credentials sync resolve-external-subscriptions start restart stop logs build test lint format typecheck clean

COMPOSE ?= docker compose
ENV_FILE ?= .env
BACKUP ?=
DB ?= control-plane
export DB NAME
DRY_RUN ?=
SYNC_FLAGS := $(if $(DRY_RUN),--dry-run,)
COMPOSE_CMD = $(COMPOSE) --env-file "$(ENV_FILE)"
COMPOSE_RUN = VPN_ENV_FILE="$(ENV_FILE)" $(COMPOSE_CMD)
PREPARE_DATA = sh scripts/prepare-data.sh
CONTAINER_DATA_FILE := /app/data/control-plane.db

init: $(ENV_FILE) init-data

$(ENV_FILE):
	@umask 077 && temporary=$$(mktemp "$@.XXXXXXXX") && trap 'rm -f "$$temporary"' EXIT && \
	  key=$$(openssl rand -base64 32) && key=$$(printf '%s' "$$key" | tr '+/' '_-') && \
	  { sed '/^VPN_STORAGE_KEY=/d' .env.sample && printf '\nVPN_STORAGE_KEY=%s\n' "$$key"; } > "$$temporary" && \
	  { ln "$$temporary" "$@" || test -f "$@"; }

init-data: $(ENV_FILE)
	VPN_ENV_FILE="$(ENV_FILE)" $(PREPARE_DATA) init $(COMPOSE_CMD)

db-new:
	PYTHONPATH=src python3 -m vpn_control_plane.db.changelog "$$DB" "$$NAME"

db-status:
	$(COMPOSE_RUN) run --rm --build --no-deps -T dev python -m vpn_control_plane.db status

db-migrate:
	@set -e; active=$$($(COMPOSE_RUN) ps --status running -q app); \
	  if [ -n "$$active" ]; then echo "Run make stop before make db-migrate." >&2; exit 1; fi
	$(COMPOSE_RUN) run --rm --build --no-deps -T dev python -m vpn_control_plane.db migrate

restore-data: $(ENV_FILE)
	test -r "$(BACKUP)" || (echo "Usage: make restore-data BACKUP=/path/to/control-plane.db, data.tar.gz or data.json" && exit 2)
	VPN_ENV_FILE="$(ENV_FILE)" $(PREPARE_DATA) restore $(COMPOSE_CMD) < "$(BACKUP)"

backup-data: $(ENV_FILE)
	mkdir -p backups
	$(COMPOSE_RUN) run --rm --build dev python -m vpn_control_plane.backup data --output /app/backups/control-plane-$$(date +%Y%m%d-%H%M%S).db

backup-secrets: $(ENV_FILE)
	mkdir -p backups
	$(COMPOSE_RUN) run --rm --build dev python -m vpn_control_plane.backup secrets --env-file /app/.env --output /app/backups/env.encrypted

service-credentials: $(ENV_FILE) init-data
	$(COMPOSE_RUN) run --rm --build dev python -m vpn_control_plane.data.credentials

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
