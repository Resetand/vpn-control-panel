# VPN Control Plane

Single Docker Compose app for a private VPN setup.

## Install

Install Docker if needed:

```bash
curl -fsSL https://get.docker.com | sudo sh
```

Clone the project into the server directory:

```bash
git clone https://github.com/resetand/vpn-control-panel.git /opt/vpn-control-panel && cd /opt/vpn-control-panel
```

Initialize files:

```bash
make init
```

This creates `.env` with a random `VPN_STORAGE_KEY` and initializes `data/control-plane.db`. Save the key with your secured recovery materials. Follow the [upgrade steps](#upgrade-an-existing-installation) if the host already has a legacy configuration.

Edit `.env`:

```bash
VPN_HOST_DATA_DIR=./data
VPN_HOST_HTTP_BIND=127.0.0.1
VPN_HOST_HTTP_PORT=8080
VPN_SUBSCRIPTION_ROUTE=/s/
VPN_SUBSCRIPTION_LEGACY_ROUTES=/sub/,/sub/9f3aKx7PqLm2Zr8/
VPN_SUBSCRIPTION_DOMAIN=your-domain.example
VPN_SUBSCRIPTION_PORT=443
VPN_SUBSCRIPTION_CERT_PATH=/etc/letsencrypt/live/your-domain.example
BACKUP_SECRETS_SSH_KEY=
REPORT_TELEGRAM_ENABLED=false
REPORT_TELEGRAM_SCHEDULE="0 3 * * *"
GEOFILES_UPDATE_ENABLED=false
GEOFILES_UPDATE_SCHEDULE="0 3 * * *"
VPN_TELEGRAM_ALLOWED_USER_IDS=123456789
VPN_TELEGRAM_ALLOWED_CHAT_ID=
VPN_TELEGRAM_ADMIN_IDS=123456789
VPN_DEFAULT_VLESS_FLOW=xtls-rprx-vision
```

Compose mounts `VPN_HOST_DATA_DIR` at `/app/data`. Set it to a dedicated directory if you keep state elsewhere. Keep `.env` outside the data directory.

To enable the bot or HTTP backup, run `make service-credentials` and enter the tokens at the hidden prompts. A blank answer disables the corresponding service. The Telegram bot reads its token on startup, so restart the app after changing it. The HTTP route checks its token on each request.

Public subscription URLs depend on the domain, port and route above. The database preserves existing `subId` values and any historical token salt. On a new installation the default public token is the random `subId`. If you need an HMAC salt on a new installation, run `make .env`, set `VPN_SUBSCRIPTION_TOKEN_SALT` and then run `make init`.

Telegram `/start` access is closed by default. Set `VPN_TELEGRAM_ALLOWED_CHAT_ID` to require membership in a Telegram chat/channel, set `VPN_TELEGRAM_ALLOWED_USER_IDS=*` to allow everyone, or set `VPN_TELEGRAM_ALLOWED_USER_IDS` to a comma-separated allowlist of Telegram user IDs.

Subscription profiles are keyed by UUID in `subscriptionTypes`. Each profile has a public `code` and owns its ordered list of inbound UUIDs and its complete delivery profile, including its announcement, title, support URL, update interval, user-info header and Happ settings. The admin panel starts on `default` («Основная»). A client can override a type's list through `subscriptionInbounds`; an absent key uses that type's list, and an empty list serves no connections. Provisioning and `make sync` use the union of the managed inbounds required by all types. Leave a type's routing field empty to omit Happ rules from that subscription. Telegram admin commands `/announce`, `/unannounce` and `/set_routing` edit the default type.

Existing default and Abroad URLs keep their paths, e.g. `/s/<token>` and `/s/abroad/<token>`. Additional types use `/s/<token>?typeId=<id>`, including when deployed behind a legacy route prefix. Telegram `/abroad` issues the Abroad link when that type is configured. Older snapshots and backups are read with their original assignments, including the previous Abroad fallback. When edited, each type keeps its own effective settings.

Telegram Bot API traffic goes direct by default. Set `VPN_TELEGRAM_PROXY_URL` to a `socks5://`, `socks4://` or `http://` proxy URL (credentials inline, for example `socks5://user:password@host.docker.internal:1080`) to send the bot and reports through it, for hosts where Telegram is blocked. The proxy resolves `api.telegram.org` itself. The app container maps `host.docker.internal` to the Docker host, so the proxy can run there; keep its port closed to the outside.

Telegram reports are disabled by default. Set `REPORT_TELEGRAM_ENABLED=true` and `REPORT_TELEGRAM_SCHEDULE` to a five-field crontab expression such as `0 3 * * *` to send an automatic full backup (see below) to every `VPN_TELEGRAM_ADMIN_IDS` user. The scheduler runs inside the app container started by `make start`.

3x-UI geofiles updates are disabled by default. Set `GEOFILES_UPDATE_ENABLED=true` and `GEOFILES_UPDATE_SCHEDULE` to update geofiles on every configured node on a schedule. The job calls `panel/api/server/updateGeofile` and also tries `panel/api/custom-geo/update-all`; nodes that do not have the custom geofiles endpoint are skipped for that part. All app cron schedules are evaluated in UTC by the app container.

`VPN_SUBSCRIPTION_CERT_PATH` must point to a host directory containing:

```text
fullchain.pem
privkey.pem
```

The bundled nginx container mounts that directory read-only and terminates TLS on separate subscription and admin ports. Operational routes such as `/backup` are served on the local app bind.

3x-UI v3.0.0 or newer is required. Obtain the API token in Settings > Security > API Token and enter it on the node's configuration screen. SQLite stores the token encrypted. The app sends it as `Authorization: Bearer <token>` on 3x-UI API requests.

Issuance can reconcile different clients on different panel API endpoints concurrently. Reconciliation on a single endpoint is serialized because 3x-UI rewrites inbound settings and the shared client records behind them. Bulk apply holds an exclusive lock for the pass, and dry runs read without acquiring write locks. Each lock acquisition times out after 30 seconds and can be retried. [3x-UI client service](https://github.com/MHSanaei/3x-ui/blob/v3.2.0/web/service/client.go#L181)

When a subscription client is missing from an XUI inbound, `xuiFallbackClientEmail` can point it to a shared fallback client. Configure it on a node to apply to all node inbounds, or on a specific inbound to override the node value. If neither value is set, no configured fallback is used.

Inbound labels are unique: they name an inbound both for people and for monitoring. Any inbound (node or external) may carry two optional flags that monitoring reads instead of guessing from addresses or names:

- `critical: true` marks a failure that needs attention sooner than failures on other inbounds.
- `outage: true` marks a known outage. Monitoring stops reporting the failure and watches for recovery. Clients still see the same label.

`GET /catalog/metrics` on the app's local HTTP bind (not published through nginx) exposes one `vpn_inbound_info{inbound_id, name, node, provider, critical, outage}` series per inbound for Prometheus; `name` is the label, `node` the host of an own node, `provider` the external subscription name.

An inbound switched off on its panel (`enable: false`) gets no link in any subscription until it is switched back on.

The full backup (Telegram `/backup` and the scheduled report) needs an SSH public key in `.env`: everything secret in it is encrypted with `age` to that key. A quick way to use the first authorized key on the server is:

```bash
sed -i "s|^BACKUP_SECRETS_SSH_KEY=.*|BACKUP_SECRETS_SSH_KEY=\"$(head -n 1 ~/.ssh/authorized_keys | tr -d '\n')\"|" .env
```

The key is public; only the matching private key decrypts the backup. Without the key the bot answers `/backup` with an error instead of sending secrets in the clear.

The archive `vpn-backup-<UTC time>.tar.gz` unpacks into one directory:

```text
README.md         parts, their snapshot times, how to decrypt
decrypt.sh        decrypts every part; finds the matching key in ~/.ssh or takes -i <key>
control-plane/    manifest.txt, RESTORE.md, state.tar.gz.age (control-plane.db, .env,
                  nodes/<host>-<id>-x-ui.db and -xray-config.json)
<other parts>/    the same three files, left by other services
```

Every part follows one contract: `manifest.txt` (key=value, no secrets; `created_utc` and `recipient_fingerprint` of the key), `RESTORE.md`, and `state.tar.gz.age` (a tar.gz encrypted with `age` to the SSH key). `sh decrypt.sh` turns each into `<part>/state/`; the part's `RESTORE.md` says what to do next. The control-plane guide is `src/vpn_control_plane/backup/assets/RESTORE.md`.

Other services on the host can ride along: set `BACKUP_INCLUDE_HOST_DIR` to a host directory where each service keeps its part, and everything under it is added to the archive verbatim. The app mounts it read-only and never interprets the files. Dot-prefixed entries are skipped, which lets a producer write a temp file and rename it; names the control plane uses itself are skipped too. Unset, the stack mounts an empty `./backup-include` and the archive has only the control-plane part.

To recover the full database, stop the service, configure the matching `VPN_STORAGE_KEY` and restore the SQLite copy.

```bash
make restore-data BACKUP=/path/to/control-plane.db
```

`make restore-data` also accepts a legacy JSON file or a gzip archive with `data.json` at its root. Supply the environment values referenced by the legacy configuration. Restoring into an empty database imports the legacy Telegram and HTTP backup tokens from the environment. On an existing database, changed configuration becomes a new revision and the current service credentials are preserved. The importer matches active records to their UUIDs and rejects ambiguous matches. A record present only in the JSON backup receives a new UUID. To recover the exact identities of deleted records, restore a SQLite backup or a saved revision.

Start the service:

```bash
make start
make logs
```

`make start` starts both `app` and `nginx`. To run Compose directly, prepare the data first with `make init`, then use `docker compose up -d --build app nginx`. The nginx container validates the mounted certificate files, normalizes `VPN_SUBSCRIPTION_ROUTE`, and renders its config from `nginx/templates/subscription.conf.esh` at startup using the official nginx template entrypoint. The containers use `restart: unless-stopped`, so Docker starts them after server reboot. `VPN_HOST_HTTP_BIND=127.0.0.1` keeps the app's direct HTTP port local while nginx publishes the TLS subscription endpoint.

Check health locally:

```bash
curl http://127.0.0.1:8080/health
```

Download a consistent copy of the complete control-plane database. `BACKUP_HTTP_TOKEN` in this shell example is the value entered at the hidden HTTP backup prompt.

```bash
curl -H "Authorization: Bearer $BACKUP_HTTP_TOKEN" \
	-o vpn-control-plane.db \
	http://127.0.0.1:8080/backup
```

For migration from an externally managed reverse proxy, configure `VPN_SUBSCRIPTION_DOMAIN`, `VPN_SUBSCRIPTION_PORT`, and `VPN_SUBSCRIPTION_ROUTE` to match the old public subscription URL, then switch traffic to the bundled nginx service.

The HTTP backup contains the full SQLite database. Anyone holding the file can read client subscription keys, feed URLs and VPN connection links, including links in the cache and revision history. Only the 3x-ui API tokens and the Telegram bot token are encrypted with `VPN_STORAGE_KEY`. The HTTP backup token is checked by its fingerprint. Keep the database private and store its recovery key separately.

Create local backups from the shared backup flows:

```bash
make backup-data
make backup-secrets
```

`make backup-secrets` creates `backups/env.encrypted` only when `BACKUP_SECRETS_SSH_KEY` is set. To restore from the full Telegram backup, unpack it on a machine with the matching private key and `age` (`brew install age`), run `sh decrypt.sh`, and follow `control-plane/RESTORE.md`.

Archives made before the per-part layout (`vpn-control-plane-backup.tar.gz`) have `data.json` and the node files in the clear and `.env` in `env.encrypted`: `age -d -i ~/.ssh/id_ed25519 env.encrypted | tar -xzf -` writes `.env`.

## SQLite schema migrations

The [control-plane changelog](src/vpn_control_plane/db/changelog/control-plane) and
[admin session changelog](src/vpn_control_plane/db/changelog/admin-sessions) each start with
`001-init.sql`. Use `make db-new DB=control-plane NAME=add-client-index` to create the next SQL
file and declare its dependency. Choose `DB=admin-sessions` for the session database. Released
steps are immutable. The two historical Python migrations convert encrypted configuration snapshots.

`make db-status` shows applied and pending migrations without creating either database.
Startup applies pending steps before serving requests. To inspect a release before opening traffic,
build the image, stop the app and other writers, save both SQLite files and the matching storage key,
then run:

```sh
make db-migrate
make db-status
make start
```

The migrator validates a private SQLite copy before atomically replacing each database.
With a current database, a restart leaves its migration journal and VPN revision unchanged.
When adopting an older installation, the schema and storage key identify the steps that have
already run. Restoring a SQLite backup upgrades and verifies the staged file before installation.
A problem with the session database disables admin login while public subscriptions remain available.
To roll back an incompatible release, stop the writers and restore the saved files with the previous image.
`make backup-data` captures the control-plane database in its original format. Browser sessions are separate.

## Upgrade an existing installation

1. Run `make stop` in the old checkout and back up its state and environment. Before updating the checkout, move private legacy files into an owner-only directory **outside Git**. Preserve the relative layout, symlinks and timestamps of the JSON, numbered revisions, history, feed cache and session database. Move any retired local test databases, keys and `.env.local` there as well. Keep a working copy of the deployment `.env`, with the original subscription salt and any credentials needed for the import.
2. Update the checkout. Set `VPN_HOST_DATA_DIR` to the destination for SQLite (default `./data`). If the working `.env` has no `VPN_STORAGE_KEY`, generate it once:

```sh
(
  umask 077
  key=$(openssl rand -base64 32) && key=$(printf '%s' "$key" | tr '+/' '_-') &&
    printf '\nVPN_STORAGE_KEY=%s\n' "$key" >> .env
)
```

3. Run the import with the path to the saved configuration. For example, if the private copy is at `/srv/vpn-import`:

```sh
VPN_HOST_DATA_FILE=/srv/vpn-import/data/latest.json make init
```

For a single-file installation use `/srv/vpn-import/data.json` instead. The importer mounts the source directory read-only. It reads the legacy panel tokens, Telegram token, HTTP backup token and feed cache settings from the working environment and checks for conflicts before installing SQLite.

To validate an import before installing it, run the importer with `--dry-run` in a local Python environment. Use `--source /srv/vpn-import/data.json` for the former single-file layout, or `--cache /path/to/cache.json` for a custom legacy cache path.

```sh
uv run --locked python -m vpn_control_plane.data.migrate \
  --source /srv/vpn-import/data --destination ./data/control-plane.db --env-file .env --dry-run
```

Run `make start` and check `/health`, an existing subscription URL, HTTP `/backup` and Telegram `/backup` if enabled. Remove the imported tokens and template variables from the working `.env` once other services no longer use them. Restore a fresh SQLite backup into a separate directory using the same storage key and verify a pre-migration subscription and its history. After this check, remove the temporary import copy from the server and retain the secured pre-migration backup. Rolling back to the old JSON discards changes made since the switch.

Before upgrading an existing SQLite v1 or v2 installation, retain a consistent database backup and its matching `VPN_STORAGE_KEY`. On startup the app upgrades the active configuration, history and feed cache on a private database copy, then verifies and installs it. Older releases require the pre-upgrade backup for rollback.

## Admin panel

Open `https://<host>:433/admin/` to manage clients, subscriptions, nodes, external providers and configuration history. Set `VPN_ADMIN_PORT` and `VPN_ADMIN_PATH` in the Compose environment to change this address. The port must differ from `VPN_SUBSCRIPTION_PORT`. Paths may have multiple segments, for example `ops/admin`. Use a hostname covered by the existing TLS certificate and allow the admin TCP port in your firewall. Node.js is used only by the Docker build.

If a current or legacy subscription route starts with `/admin/`, the panel uses the first free prefix in `/admin-2/`, `/admin-3/`, and so on. For example, a legacy route at `/admin/old/` moves the panel to `/admin-2/` when that prefix is free.

1. Generate a unique password in your password manager. Run `docker compose run --rm --build --no-deps app vpn-admin-password-hash` and enter the password at the hidden prompts. With the local Python environment, use `uv run vpn-admin-password-hash`.
2. Put the complete generated Argon2id value in the server's private environment file as `VPN_ADMIN_PASSWORD_HASH='<generated value>'`. Single quotes preserve literal dollar signs. Keep the environment file readable only by the operator.
3. Run `make start` to load the hash and open the panel. With no valid hash, the admin API rejects login and public subscriptions continue to work.

A session survives an application restart and expires after seven idle days or fourteen days from login. "Выйти" closes the current browser session. "Завершить все сеансы" revokes all devices. To recover access, generate a new hash and run `make start`. The newly loaded hash invalidates earlier sessions. The private session database lives beside `control-plane.db` by default.

SQLite holds the active configuration, complete revision snapshots and application outcomes. The catalog shows the saved feed URL or static connection URI when editing a source. To replace a node’s 3x-ui API token, enter the new token in its form. The admin panel publishes changes and restores earlier configuration as new revisions. See the [SQLite schema](docs/relational-configuration.md).

Edits across the catalog, clients and subscription settings share one tab-local draft. Review the combined diff and save once to create a single revision. Drag connection rows by their handles to set subscription order. Keyboard users can pick up a row with Space, move it with arrow keys and drop it with Space.

In Compose, Uvicorn trusts forwarded HTTPS headers from the bundled nginx at its fixed bridge address. The dedicated ingress network defaults to `172.30.94.0/24`. If that range is in use, set `VPN_COMPOSE_NETWORK_PREFIX` to the first three octets of an available private /24 before starting. If deploying with another reverse proxy, forward the original Host including the port, overwrite the forwarded scheme and client address, and configure Uvicorn's `FORWARDED_ALLOW_IPS` with the trusted proxy address. Keep the backend HTTP port private.

Deleting a client removes its subscription from the control plane. Existing exported keys can still work on 3x-ui or at an external provider. After saving, the panel shows the outcome for each node and provider it contacted. Reloading the page or restarting the app preserves this result. Retry applies the current revision without creating another version. A revision without a recorded outcome is shown as unverified.

## External subscriptions

Reuse inbounds from an upstream subscription feed by declaring it in the configuration:

```json
"externalSubscriptions": [
  { "id": "911ad025-af88-42ac-b204-dd7cf157dada", "name": "blanc", "url": "https://example.test/sub", "updateInterval": 60 }
]
```

A background job (also runnable manually with `make resolve-external-subscriptions`) fetches each feed, keeps inbounds whose label matches the optional `inboundFilter` regex, and updates the cache in `control-plane.db`. It generates a `slug` from each label (e.g. `Netherlands, Extra Whitelist Delta` becomes `netherlands-extra-whitelist-delta`).

An external inbound selects a feed by UUID. A `slug` selector finds an exact entry. A `regex` selector picks the first matching label in feed order.

```json
"externalInbounds": [
  {
    "id": "72d48088-3d0d-4b55-87ec-2b01e1e6e75f",
    "label": "🇩🇪 Германия",
    "feedId": "911ad025-af88-42ac-b204-dd7cf157dada",
    "selectorKind": "regex",
    "selector": "франкфурт"
  }
]
```

Clients see the configured label. Renaming a feed or an inbound preserves the assignment. The app resolves the upstream link at request time and skips it if the selector has no match.

## Commands

```bash
make init                         # create .env and initialize the SQLite database
make service-credentials          # set optional bot and HTTP backup tokens
make resolve-external-subscriptions   # refresh external subscription feeds
make restore-data BACKUP=file.db  # recover the SQLite database while stopped
make backup-data                  # create a complete SQLite copy
make backup-secrets               # create encrypted .env backup when SSH key is configured
make start                        # build and start app + nginx
make logs                         # follow logs
make stop                         # stop containers
make clean                        # remove local build/test artifacts
```
