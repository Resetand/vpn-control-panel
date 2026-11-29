#!/bin/sh
set -eu

mode=$1
shift

# Interpret custom paths using the same dotenv rules as Compose's bind mounts.
compose_environment=$(printf 'services: {}\n' | "$@" -f - config --environment)
destination=$(printf '%s\n' "$compose_environment" | sed -n 's/^VPN_HOST_DATA_DIR=//p')
legacy_override=$(printf '%s\n' "$compose_environment" | sed -n 's/^VPN_HOST_DATA_FILE=//p')
destination=${destination:-./data}
legacy=${legacy_override:-./data.json}

umask 077
mkdir -p "$destination"
if [ "$mode" = restore ]; then
    active=$("$@" ps -q app)
    set -- "$@" run --build --rm -T dev python -m vpn_control_plane.backup restore
    if [ -z "$active" ]; then
        set -- "$@" --offline
    fi
    exec "$@"
fi

database=$destination/control-plane.db
if [ -L "$database" ]; then
    printf '%s must be a regular database file.\n' "$database" >&2
    exit 1
fi
if [ -f "$database" ] && [ -s "$database" ]; then
    exit 0
fi
if [ -e "$database" ]; then
    printf 'The database at %s is empty or unreadable.\n' "$database" >&2
    exit 1
fi

head=$destination/latest.json
if [ -e "$head" ] || [ -L "$head" ] || [ -d "$destination/.history" ]; then
    legacy=$head
fi
legacy_name=$(basename "$legacy")
legacy_directory=$(dirname "$legacy")
legacy_history=$legacy_directory/.$legacy_name.history
if [ -f "$legacy" ] && [ -s "$legacy" ]; then
    active=$("$@" ps -q app)
    if [ -n "$active" ]; then
        printf 'Run make stop before importing the database.\n' >&2
        exit 1
    fi
    legacy_directory=$(cd "$legacy_directory" && pwd -P)
    set -- "$@" run --build --rm -T
    # Absolute paths under the old container mount refer to files in the directory being migrated.
    # shellcheck disable=SC2016
    exec "$@" --volume "$legacy_directory:/legacy:ro" dev sh -c '
        case "${VPN_ADMIN_SESSIONS_FILE:-}" in
            /app/data/*) export VPN_ADMIN_SESSIONS_FILE="${VPN_ADMIN_SESSIONS_FILE#/app/data/}" ;;
        esac
        case "${VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED:-}" in
            /app/data/*) export VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED="/legacy/${VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED#/app/data/}" ;;
        esac
        exec python -m vpn_control_plane.data.migrate --source "$1" --destination /app/data/control-plane.db
    ' migrate "/legacy/$legacy_name"
fi
if [ -n "${legacy_override:-}" ] || [ -e "$legacy" ] || [ -L "$legacy" ] || [ -d "$legacy_history" ] || [ "$legacy" = "$head" ]; then
    printf 'Cannot read the legacy configuration at %s.\n' "$legacy" >&2
    exit 1
fi
exec "$@" run --build --rm -T dev python -m vpn_control_plane.data.migrate --initialize --destination /app/data/control-plane.db
