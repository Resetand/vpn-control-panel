# Restoring the VPN control plane

`manifest.txt` records the snapshot time, node list and node download failures. Run `sh decrypt.sh` from the backup root. It writes the files below to `control-plane/state/`.

| File | Contents |
| --- | --- |
| `control-plane.db` | Consistent SQLite copy with published configuration, history, feed cache and service credentials. |
| `.env` | Runtime settings and `VPN_STORAGE_KEY`, which the database needs to decrypt its stored credentials. |
| `nodes/<host>-<id>-x-ui.db` | 3x-ui panel database with inbounds, clients, keys and panel settings. |
| `nodes/<host>-<id>-xray-config.json` | Generated Xray configuration for reference. |
| `nodes/node-backup-errors.txt` | Download failures, when present. |

Supply the TLS certificates and host-specific Compose overrides separately. Admin browser sessions live in a separate database. Log in again on a fresh host.

## Control plane

Use a checkout that supports the backed-up SQLite schema. Stop the service and any background CLI jobs that write to the database. If replacing a live installation, save its current database and `.env` before proceeding.

On a fresh host, install the recovered `.env` and use the packaged `make restore-data` command. For an HTTP or Make backup, supply the `.env` containing the matching `VPN_STORAGE_KEY` separately.

```sh
state=/path/to/backup/control-plane/state
install -m 0600 "$state/.env" .env
make restore-data BACKUP="$state/control-plane.db"
```

Compose restores into `VPN_HOST_DATA_DIR`, which defaults to `./data`. The restore checks database integrity and key compatibility on a temporary file before replacing `control-plane.db`. If the stopped target still has SQLite journal files, recover or checkpoint its existing database before trying again.

Keep the previous public subscription domain, port and routes so old URLs reach the restored service. Put the certificate at `VPN_SUBSCRIPTION_CERT_PATH`, point DNS to the recovered host and run `make start`. Check `/health`, a previously issued subscription URL and any configured backup endpoints.

For a legacy `data.json` or gzip archive containing `data.json`, `make restore-data BACKUP=<path>` publishes the imported configuration as a revision and keeps the service credentials already in SQLite. On a fresh installation it takes the Telegram and HTTP backup tokens from the legacy environment. If you need the original legacy revision history, import the entire legacy installation into an empty data directory as described in the repository upgrade instructions.

## A node panel

On the node, with the same or a newer 3x-ui installed:

```sh
systemctl stop x-ui
install -m 0600 /path/to/state/nodes/<host>-<id>-x-ui.db /etc/x-ui/x-ui.db
rm -f /etc/x-ui/x-ui.db-wal /etc/x-ui/x-ui.db-shm
systemctl start x-ui
```

Restore the node certificates and test a VPN link issued before the backup. Run `make sync DRY_RUN=1` on the control plane to compare the restored panel with the published configuration.
