This file provides guidance to Coding Agents working in this repository.
The project author prefers to keep russian language for a communication with agents.

## What this is

A self-hosted VPN control plane. Users interact through a **Telegram bot** to get VPN access. Their VPN clients receive connection links via an **HTTP subscription endpoint**. The system wraps one or more [3x-ui](https://github.com/MHSanaei/3x-ui) panels and stores its source of truth in `data/control-plane.db`.

## Project layout

```
src/vpn_control_plane/   — application source
  app.py                 — FastAPI factory + lifespan (composition root)
  config.py              — settings (env vars)
  provisioning.py        — client provisioning across nodes
  data/                  — state models, revision store and legacy JSON import
  db/changelog/          — ordered Yoyo migrations for control-plane and admin-sessions
  subscription/          — subscription link assembly and HTTP rendering
  xui/                   — 3x-ui panel API client
  telegram/              — Telegram bot (aiogram)
  http/                  — FastAPI routes
  crons/                 — scheduled jobs (geofiles, reports)
  backup/                — backup assembly
tests/                   — pytest test suite
data/                    — runtime state (control-plane.db and browser-session database)
.env                     — environment config; copy from .env.sample
```

## Running the project

**Production** — Docker Compose is the primary deployment mechanism:

```
make init      # create .env and initialize the SQLite database
make start     # build images and start (docker compose up -d)
make stop      # stop containers
make restart   # rebuild and restart
make logs      # follow logs
make db-status # show applied and pending SQLite migrations
make db-migrate # migrate offline before opening traffic
make sync      # reconcile the active configuration with the 3x-ui panels
```

For a legacy installation, stop the app and add `VPN_STORAGE_KEY` to `.env` before the first `make init`. It imports the former `data/latest.json` or `data.json` with its history. `VPN_HOST_DATA_FILE` selects a custom source if the target data directory has no legacy configuration. See the upgrade steps in `README.md`.

**Development** — tests and linters also run inside Docker (no local Python install required):

```
make test        # `pytest` for local dev
make lint        # `ruff check` for local dev
make format      # `ruff format` for local dev
make typecheck   # `mypy` for local dev
```

## 3x-ui API

When changing `src/vpn_control_plane/xui/`, use the [upstream OpenAPI schema](https://raw.githubusercontent.com/MHSanaei/3x-ui/main/frontend/public/openapi.json). For a specific panel version, check its own `/panel/api/openapi.json`.

## Core domain concepts

**Nodes and inbounds.** A node represents a 3x-ui panel. Nodes, inbounds, feeds, subscription profiles and clients have stable UUIDs. Use these UUIDs for admin operations, assignments and record history. A managed inbound stores the numeric inbound ID assigned by its panel.

**Clients and profiles.** A profile owns an ordered list of inbound UUIDs. A client can inherit the list or override it, including with an empty list. Public subscription URLs use a client token and a profile code. Provisioning addresses the panel client by its separate 3x-ui email.

**External inbounds.** An external inbound has a fixed URI or selects an entry in a feed by the feed UUID and a slug or regular expression.

## Key invariants

**Provisioning is idempotent.** Creating a client that already exists on a node is safe — the code checks before adding and only fills in missing inbounds. Concurrent requests for the same client are serialized per-client.

**Subscription delivery is fault-tolerant.** If one node is unreachable, links from other nodes are still returned. Traffic stats are best-effort and never block link delivery.

**Subscription IDs have a migration path.** Clients have a live `subId` and an optional legacy ID; old URLs redirect to the canonical one rather than returning 404.

