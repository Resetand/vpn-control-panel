fail() {
    echo "nginx config error: $1" >&2
    return 1
}

if [ -z "${VPN_SUBSCRIPTION_DOMAIN:-}" ]; then
    fail "VPN_SUBSCRIPTION_DOMAIN is required" || return 1 2>/dev/null || exit 1
fi

VPN_SUBSCRIPTION_PORT="${VPN_SUBSCRIPTION_PORT:-443}"
case "$VPN_SUBSCRIPTION_PORT" in
    ''|*[!0-9]*)
        fail "VPN_SUBSCRIPTION_PORT must be a number between 1 and 65535" || return 1 2>/dev/null || exit 1
        ;;
esac
if [ "$VPN_SUBSCRIPTION_PORT" -lt 1 ] || [ "$VPN_SUBSCRIPTION_PORT" -gt 65535 ]; then
    fail "VPN_SUBSCRIPTION_PORT must be between 1 and 65535" || return 1 2>/dev/null || exit 1
fi

normalize_route() {
    printf '%s' "$1" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//; s#^/*##; s#/*$##'
}

route=$(normalize_route "${VPN_SUBSCRIPTION_ROUTE:-/s/}")
if [ -z "$route" ]; then
    fail "VPN_SUBSCRIPTION_ROUTE must not be empty" || return 1 2>/dev/null || exit 1
fi

cert_dir="${NGINX_CERT_DIR:-/etc/nginx/certs}"
if [ ! -f "$cert_dir/fullchain.pem" ]; then
    fail "certificate file is missing: $cert_dir/fullchain.pem" || return 1 2>/dev/null || exit 1
fi
if [ ! -f "$cert_dir/privkey.pem" ]; then
    fail "certificate file is missing: $cert_dir/privkey.pem" || return 1 2>/dev/null || exit 1
fi

VPN_ADMIN_PORT=${VPN_ADMIN_PORT-433}
case "$VPN_ADMIN_PORT" in
    ''|0*|*[!0-9]*|??????*)
        fail "VPN_ADMIN_PORT must be a number between 1 and 65535" || return 1 2>/dev/null || exit 1 ;;
esac
if [ "$VPN_ADMIN_PORT" -gt 65535 ] || [ "$VPN_ADMIN_PORT" -eq "$VPN_SUBSCRIPTION_PORT" ]; then
    fail "VPN_ADMIN_PORT must be between 1 and 65535 and differ from VPN_SUBSCRIPTION_PORT" || return 1 2>/dev/null || exit 1
fi
export VPN_SUBSCRIPTION_PORT VPN_ADMIN_PORT
export VPN_SUBSCRIPTION_ROUTE_NORMALIZED="/$route/"

route_pattern=""
seen_routes=" "
append_location() {
    normalized=$(normalize_route "$1")
    if [ -z "$normalized" ]; then
        return
    fi
    case "$seen_routes" in
        *" /$normalized/ "*) return ;;
    esac
    seen_routes="${seen_routes}/$normalized/ "
    if [ -z "$route_pattern" ]; then
        route_pattern="/$normalized/"
    else
        route_pattern="$route_pattern|/$normalized/"
    fi
}

append_location "$route"
strip_csv_quotes() {
    csv_value=$(printf '%s' "$1" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    case "$csv_value" in
        \"*\"|\'*\') csv_value=${csv_value#?}; csv_value=${csv_value%?} ;;
    esac
    printf '%s' "$csv_value"
}

legacy_routes=$(strip_csv_quotes "${VPN_SUBSCRIPTION_LEGACY_ROUTES-/sub/}")
while [ -n "$legacy_routes" ]; do
    item=${legacy_routes%%,*}
    if [ "$item" = "$legacy_routes" ]; then
        legacy_routes=""
    else
        legacy_routes=${legacy_routes#*,}
    fi
    append_location "$(strip_csv_quotes "$item")"
done

export VPN_SUBSCRIPTION_ROUTES_PATTERN="^($route_pattern)"

# FastAPI and the TLS listener must mount the same prefix.
admin_path=$(normalize_route "${VPN_ADMIN_PATH-/admin}")
case "$admin_path/" in
    /*|*//*|*[!a-zA-Z0-9_/-]*|health/*|backup/*|catalog/*|docs/*|redoc/*|openapi/*)
        fail "VPN_ADMIN_PATH is invalid or reserved" || return 1 2>/dev/null || exit 1 ;;
esac
VPN_ADMIN_PREFIX="/$admin_path"
if [ "$VPN_ADMIN_PREFIX" = /admin ]; then
    suffix=2
    while :; do
        case "$seen_routes" in
            *" $VPN_ADMIN_PREFIX/"*) VPN_ADMIN_PREFIX="/admin-$suffix"; suffix=$((suffix + 1)) ;;
            *) break ;;
        esac
    done
else
    for public_route in $seen_routes; do
        case "$VPN_ADMIN_PREFIX/ $public_route" in
            "$public_route"*|*" $VPN_ADMIN_PREFIX/"*)
                fail "VPN_ADMIN_PATH overlaps a subscription route" || return 1 2>/dev/null || exit 1 ;;
        esac
    done
fi
export VPN_ADMIN_PREFIX
