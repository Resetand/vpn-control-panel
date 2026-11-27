#!/bin/sh
set -eu

mode=$1
shift

if [ "$mode" = local-init ] || [ "$mode" = local-run ]; then
    destination=./local/data
    legacy=./data.local.json
else
    # Use Compose's dotenv parser so a quoted or interpolated custom path has
    # exactly the same meaning here as it has in a volume declaration.
    compose_environment=$(printf 'services: {}\n' | "$@" -f - config --environment)
    destination=$(printf '%s\n' "$compose_environment" | sed -n 's/^VPN_HOST_DATA_DIR=//p')
    legacy=$(printf '%s\n' "$compose_environment" | sed -n 's/^VPN_HOST_DATA_FILE=//p')
    destination=${destination:-./data}
    legacy=${legacy:-./data.json}
fi

head=$destination/latest.json
legacy_name=$(basename "$legacy")
legacy_directory=$(dirname "$legacy")
legacy_history=$legacy_directory/.$legacy_name.history
if [ -f "$head" ] && [ -s "$head" ]; then
    if [ ! -L "$head" ] && [ -f "$legacy" ]; then
        if [ "$head" -ef "$legacy" ] && [ -d "$legacy_history" ]; then
            printf 'Choose a separate VPN_HOST_DATA_DIR to migrate %s and its history.\n' "$legacy" >&2
            exit 1
        fi
        if [ ! "$head" -ef "$legacy" ] && [ ! -d "$destination/.history" ]; then
            printf 'Both %s and %s exist. Move the unversioned %s aside to migrate the legacy configuration.\n' "$head" "$legacy" "$head" >&2
            exit 1
        fi
    fi
    exit 0
fi
if [ -e "$head" ] || [ -L "$head" ]; then
    printf 'The active configuration at %s is empty or unreadable.\n' "$head" >&2
    exit 1
fi

umask 077
mkdir -p "$destination"
if [ -f "$legacy" ]; then
    legacy_directory=$(cd "$legacy_directory" && pwd -P)
    case "$mode" in
        local-*)
            active=
            if [ -f local/docker-compose.local.yml ]; then
                active=$("$@" -f local/docker-compose.local.yml ps -q app)
            fi
            stop_command="make stop-local"
            set -- "$@" run --build --rm -T --user "$(id -u):$(id -g)"
            ;;
        *)
            active=$("$@" ps -q app)
            stop_command="make stop"
            set -- "$@" run --build --rm -T
            ;;
    esac
    if [ -n "$active" ]; then
        printf 'Run %s before migrating %s.\n' "$stop_command" "$legacy" >&2
        exit 1
    fi
    # An absolute sidecar under the old container's data mount moves with it.
    # Relative settings are already interpreted by the migration CLI.
    # shellcheck disable=SC2016
    exec "$@" --volume "$legacy_directory:/legacy:ro" dev sh -c '
        case "${VPN_ADMIN_SESSIONS_FILE:-}" in
            /app/data/*) export VPN_ADMIN_SESSIONS_FILE="${VPN_ADMIN_SESSIONS_FILE#/app/data/}" ;;
        esac
        case "${VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED:-}" in
            /app/data/*) export VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED="${VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED#/app/data/}" ;;
        esac
        exec python -m vpn_control_plane.data.migrate --source "$1" --destination /app/data
    ' migrate "/legacy/$legacy_name"
fi

if [ -e "$legacy" ] || [ -L "$legacy" ] || [ -e "$legacy_history" ] || [ -L "$legacy_history" ]; then
    printf 'Cannot read the legacy configuration at %s.\n' "$legacy" >&2
    exit 1
fi
case "$mode" in
    local-run)
        printf 'Configuration is missing. Run make init-local first.\n' >&2
        exit 1
        ;;
    local-init)
        ;;
    *)
        case "${legacy#./}" in
            data.json|"${head#./}") ;;
            *)
                if [ "$legacy_name" != latest.json ] || [ ! "$legacy_directory" -ef "$destination" ]; then
                    printf 'Configured legacy file %s does not exist.\n' "$legacy" >&2
                    exit 1
                fi
                ;;
        esac
        ;;
esac

if [ "$mode" = restore ]; then
    exit 0
fi
for entry in "$destination"/.history "$destination"/[0-9]*.json; do
    if [ -e "$entry" ] || [ -L "$entry" ]; then
        printf 'Configuration history exists but %s is missing. Restore the active configuration first.\n' "$head" >&2
        exit 1
    fi
done

seed=$(mktemp "$destination/.seed.XXXXXXXX")
trap 'rm -f "$seed"' EXIT
if [ "$mode" = local-init ]; then
    cat local/data.local.json.sample > "$seed"
else
    printf '{\n  "nodes": [],\n  "externalInbounds": [],\n  "clients": [],\n  "subscriptionTypes": {\n    "default": {"label": "Основная", "inboundTags": []},\n    "abroad": {"label": "Abroad", "inboundTags": [], "profileTitle": "Abroad"}\n  }\n}\n' > "$seed"
fi
# Publish a complete seed without replacing a head created by another process.
ln "$seed" "$head" || [ -f "$head" ]
if [ "$mode" = local-init ]; then
    printf 'Created %s. Set the node host, port, basePath and apiToken before the first start.\n' "$head"
fi
