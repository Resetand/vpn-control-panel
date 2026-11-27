# Restoring the VPN control plane

`manifest.txt` says when the snapshot was taken, which nodes it covers and how many could not
be fetched. Run `sh decrypt.sh` from the backup root. The files below are in `control-plane/state/`.

| File | Contents |
| --- | --- |
| `data.json` | Control-plane state: nodes, inbounds, clients, subscription settings. |
| `configuration-history/` | Configuration revisions through the included `data.json`. |
| `.env` | Control-plane settings and secrets: bot token, panel API tokens, subscription salt. |
| `external_subscriptions.resolved.json` | Cache of external subscription links, if the host had it. |
| `nodes/<host>-<id>-x-ui.db` | 3x-ui panel database of a node: inbounds, clients, panel settings. |
| `nodes/<host>-<id>-xray-config.json` | Xray configuration the panel generated; reference only. |
| `nodes/node-backup-errors.txt` | Present only when some node files could not be fetched. |

Not in the backup: TLS certificates (the subscription domain and the nodes) and files that
exist only on the host, such as a server-local `docker-compose.override.yml`.

## Control plane

To recover the current configuration and its archived revisions, use a fresh target with an
empty `data/` directory. Stop the control plane first if it is running on the target. In a
checkout of the control-plane repository, run the commands below with the absolute path to
the decrypted state.

```sh
state=/path/to/backup/control-plane/state
install -m 0600 "$state/.env" .env
if [ -d "$state/configuration-history" ] && [ ! -e "$state/.data.json.history" ]; then
  ln -s configuration-history "$state/.data.json.history"
fi
make init VPN_HOST_DATA_FILE="$state/data.json"
```

The migration reads `.data.json.history/` next to the source `data.json` and restores the
revision numbers and metadata. Check that `data/latest.json` points to the recovered revision.
To restore only the current configuration into an existing installation as a new revision,
run `make restore-data BACKUP="$state/data.json"`.

The migration restores the default external subscription cache at
`data/external_subscriptions.resolved.json`. If `VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED` sets
a custom path, install the archived cache there. When the backup has no cache, run
`make resolve-external-subscriptions` before the first start so clients receive the
external links on their next refresh.

Put a certificate for `VPN_SUBSCRIPTION_DOMAIN` at `VPN_SUBSCRIPTION_CERT_PATH`, point the DNS
name at the host, then `make start`. Check `/health`, a known subscription URL and `/backup`
in the bot.

## A node panel

On the node, with the same or a newer 3x-ui installed:

```sh
systemctl stop x-ui
install -m 0600 /path/to/state/nodes/<host>-<id>-x-ui.db /etc/x-ui/x-ui.db
rm -f /etc/x-ui/x-ui.db-wal /etc/x-ui/x-ui.db-shm
systemctl start x-ui
```

The database keeps inbounds, clients, keys and the panel's own settings. Then
`make sync DRY_RUN=1` on the control plane should report no changes for that node.
