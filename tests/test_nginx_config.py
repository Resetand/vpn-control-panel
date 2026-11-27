from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from vpn_control_plane.config import Settings

SCRIPT = Path("nginx/subscription-env.sh")
TEMPLATE = Path("nginx/templates/subscription.conf.esh")


def run_subscription_env_script(
    route: str = "s",
    *,
    legacy_routes: str = "/sub/",
    output_var: str = "VPN_SUBSCRIPTION_ROUTE_NORMALIZED",
    admin_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    cert_dir = Path("/tmp/vpn-control-plane-test-certs")
    return subprocess.run(
        [
            "sh",
            "-c",
            f"mkdir -p {cert_dir} "
            f"&& : > {cert_dir}/fullchain.pem "
            f"&& : > {cert_dir}/privkey.pem "
            f"&& VPN_SUBSCRIPTION_DOMAIN=resetand.my.id VPN_SUBSCRIPTION_PORT=2096 VPN_SUBSCRIPTION_ROUTE='{route}' "
            f"VPN_SUBSCRIPTION_LEGACY_ROUTES='{legacy_routes}' "
            f"NGINX_CERT_DIR={cert_dir} "
            f". {SCRIPT.resolve()} "
            f'&& eval "printf \'%s\' \\"\\${output_var}\\""',
        ],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, **(admin_env or {})},
    )


def test_nginx_template_uses_official_envsubst_variables() -> None:
    template = TEMPLATE.read_text(encoding="utf-8")

    assert "listen ${VPN_SUBSCRIPTION_PORT} ssl http2;" in template
    assert "server_name ${VPN_SUBSCRIPTION_DOMAIN};" in template
    assert "location ~ ${VPN_SUBSCRIPTION_ROUTES_PATTERN}" in template
    assert "proxy_pass http://app:8080;" in template
    assert "location /" in template
    assert "/backup" not in template
    assert "/catalog" not in template


def test_nginx_startup_helper_normalizes_subscription_route() -> None:
    result = run_subscription_env_script("sub")

    assert result.returncode == 0
    assert result.stdout == "/sub/"


def test_nginx_startup_helper_builds_main_and_legacy_subscription_locations() -> None:
    result = run_subscription_env_script(
        "s",
        legacy_routes="/sub/,/sub/9f3aKx7PqLm2Zr8/",
        output_var="VPN_SUBSCRIPTION_ROUTES_PATTERN",
    )

    assert result.returncode == 0
    assert result.stdout == "^(/s/|/sub/|/sub/9f3aKx7PqLm2Zr8/)"


def test_nginx_startup_helper_reports_missing_tls_files() -> None:
    missing_dir = Path("/tmp/vpn-control-plane-missing-certs")
    result = subprocess.run(
        [
            "sh",
            "-c",
            f"rm -rf {missing_dir} && VPN_SUBSCRIPTION_DOMAIN=resetand.my.id NGINX_CERT_DIR={missing_dir} "
            f". {SCRIPT.resolve()}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert f"certificate file is missing: {missing_dir}/fullchain.pem" in result.stderr


def test_nginx_exposes_only_free_admin_prefix_with_legacy_routes() -> None:
    result = run_subscription_env_script(
        "/admin/current/",
        legacy_routes='/sub/, "/admin-2/old/"',
        output_var="VPN_ADMIN_PREFIX",
    )
    assert result.returncode == 0
    assert result.stdout == "/admin-3"
    template = TEMPLATE.read_text()
    assert "location = ${VPN_ADMIN_PREFIX} " in template
    assert "location ^~ ${VPN_ADMIN_PREFIX}/ " in template


@pytest.mark.parametrize("path", ["/admin", "tenant/admin", " /tenant/admin/ "])
def test_admin_ingress_and_app_agree_on_path(path: str) -> None:
    env = {"VPN_ADMIN_PATH": path}
    settings = Settings.model_validate({**env, "VPN_TELEGRAM_BOT_TOKEN": "token", "VPN_TELEGRAM_ADMIN_IDS": "1"})
    result = run_subscription_env_script(admin_env=env, output_var="VPN_ADMIN_PREFIX")
    assert result.returncode == 0
    assert result.stdout == settings.admin_prefix == "/" + path.strip().strip("/")


@pytest.mark.parametrize("path", ["/", "/bad//path", "/ops/../x", "/ops;$host", "/backup", "/s/panel", "/s"])
def test_admin_ingress_rejects_invalid_and_overlapping_routes(path: str) -> None:
    env = {"VPN_ADMIN_PATH": path, "VPN_SUBSCRIPTION_ROUTE": "/s/"}
    assert run_subscription_env_script(admin_env=env).returncode != 0
    with pytest.raises(ValueError):
        _ = Settings.model_validate(
            {**env, "VPN_TELEGRAM_BOT_TOKEN": "token", "VPN_TELEGRAM_ADMIN_IDS": "1"}
        ).admin_prefix


@pytest.mark.parametrize("port", ["0", "65536", "two", "2096"])
def test_admin_listener_requires_a_separate_valid_port(port: str) -> None:
    assert run_subscription_env_script(admin_env={"VPN_ADMIN_PORT": port}).returncode != 0
