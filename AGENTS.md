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
  data/                  — state models, revision store and legacy migration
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

**Nodes and inbounds.** A *node* is a 3x-ui panel instance. Each node has one or more *inbounds* — VPN entry points (e.g., VLESS over TCP). Every inbound — whether on a node or a static external URI — has a unique short *tag*. Tags are the routing unit for both provisioning and subscription delivery.

**Clients.** A *client* is a provisioned VPN user. Each configured subscription type has its own ordered list of tags. Clients use that list or an override for the same type. An explicitly empty override produces an empty subscription. A client's subscription URL resolves to a bundle of connection links — one per allowed inbound.

**External inbounds.** Static URIs (e.g., WireGuard configs) can be declared alongside node inbounds. Same tag-based routing, served as static links.

## Key invariants

**Provisioning is idempotent.** Creating a client that already exists on a node is safe — the code checks before adding and only fills in missing inbounds. Concurrent requests for the same client are serialized per-client.

**Subscription delivery is fault-tolerant.** If one node is unreachable, links from other nodes are still returned. Traffic stats are best-effort and never block link delivery.

**Subscription IDs have a migration path.** Clients have a live `subId` and an optional legacy ID; old URLs redirect to the canonical one rather than returning 404.

