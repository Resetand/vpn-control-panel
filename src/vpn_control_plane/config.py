from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from vpn_control_plane.crons.base import validate_cron_expression


def _strip_wrapping_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1].strip()
    return value


def _split_csv(value: object) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        normalized = _strip_wrapping_quotes(value)
        return {_strip_wrapping_quotes(item) for item in normalized.split(",") if _strip_wrapping_quotes(item)}
    if isinstance(value, (list, tuple, set, frozenset)):
        return {str(item).strip() for item in value if str(item).strip()}
    if isinstance(value, (int, float, bool)):
        text = str(value).strip()
        return {text} if text else set()
    text = str(value).strip()
    return {text} if text else set()


def _split_csv_or_wildcard(value: object) -> set[str] | None:
    if isinstance(value, str) and _strip_wrapping_quotes(value) == "*":
        return None
    return _split_csv(value)


def _split_csv_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = _strip_wrapping_quotes(value)
        return [_strip_wrapping_quotes(item) for item in normalized.split(",") if _strip_wrapping_quotes(item)]
    if isinstance(value, (list, tuple, set, frozenset)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


def normalize_subscription_route(value: str) -> str:
    value = value.strip().strip("/")
    if not value:
        raise ValueError("subscription route must not be empty")
    return f"/{value}/"


def normalize_subscription_routes(value: object) -> list[str]:
    routes: list[str] = []
    seen: set[str] = set()
    for item in _split_csv_list(value):
        route = normalize_subscription_route(item)
        if route not in seen:
            routes.append(route)
            seen.add(route)
    return routes


def build_public_subscription_base_url(domain: str, port: int, route: str) -> str:
    host = domain.strip().rstrip("/")
    if not host:
        raise ValueError("subscription domain must not be empty")
    port_suffix = "" if port == 443 else f":{port}"
    return f"https://{host}{port_suffix}{route.rstrip('/')}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="VPN_",
        extra="ignore",
    )

    data_file: Path = Field(default=Path("data/latest.json"), validation_alias="VPN_DATA_FILE")
    admin_path: str = Field(default="/admin", validation_alias="VPN_ADMIN_PATH")
    admin_password_hash: SecretStr | None = Field(default=None, validation_alias="VPN_ADMIN_PASSWORD_HASH")
    admin_sessions_file: Path = Field(
        default=Path("admin-sessions.sqlite3"),
        validation_alias="VPN_ADMIN_SESSIONS_FILE",
    )
    subscription_route: str = Field(default="/s/", validation_alias="VPN_SUBSCRIPTION_ROUTE")
    subscription_legacy_routes: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["/sub/"],
        validation_alias="VPN_SUBSCRIPTION_LEGACY_ROUTES",
    )
    subscription_token_salt: SecretStr | None = Field(default=None, validation_alias="VPN_SUBSCRIPTION_TOKEN_SALT")
    subscription_domain: str = Field(default="example.com", validation_alias="VPN_SUBSCRIPTION_DOMAIN")
    subscription_port: Annotated[int, Field(ge=1, le=65535)] = Field(
        default=443,
        validation_alias="VPN_SUBSCRIPTION_PORT",
    )
    subscription_cert_path: Path = Field(default=Path("./certs"), validation_alias="VPN_SUBSCRIPTION_CERT_PATH")
    telegram_bot_token: SecretStr = Field(validation_alias="VPN_TELEGRAM_BOT_TOKEN")
    # Credentials live in the URL, so keep it out of reprs and logs.
    telegram_proxy_url: SecretStr | None = Field(default=None, validation_alias="VPN_TELEGRAM_PROXY_URL")
    telegram_allowed_user_ids: Annotated[set[str] | None, NoDecode] = Field(
        default_factory=set,
        validation_alias="VPN_TELEGRAM_ALLOWED_USER_IDS",
    )
    telegram_allowed_chat_id: int | None = Field(default=None, validation_alias="VPN_TELEGRAM_ALLOWED_CHAT_ID")
    admin_telegram_ids: Annotated[set[str], NoDecode] = Field(validation_alias="VPN_TELEGRAM_ADMIN_IDS")
    default_vless_flow: str = Field(default="xtls-rprx-vision", validation_alias="VPN_DEFAULT_VLESS_FLOW")
    backup_http_token: SecretStr | None = Field(default=None, validation_alias="BACKUP_HTTP_TOKEN")
    backup_secrets_ssh_key: str | None = Field(default=None, validation_alias="BACKUP_SECRETS_SSH_KEY")
    backup_secrets_env_file: Path = Field(default=Path(".env"), validation_alias="BACKUP_SECRETS_ENV_FILE")
    # Files other services leave for the full backup; added to the archive as is.
    backup_include_dir: Path | None = Field(default=None, validation_alias="BACKUP_INCLUDE_DIR")
    report_telegram_enabled: bool = Field(default=False, validation_alias="REPORT_TELEGRAM_ENABLED")
    report_telegram_schedule: str = Field(default="0 3 * * *", validation_alias="REPORT_TELEGRAM_SCHEDULE")
    geofiles_update_enabled: bool = Field(default=False, validation_alias="GEOFILES_UPDATE_ENABLED")
    geofiles_update_schedule: str = Field(default="0 3 * * *", validation_alias="GEOFILES_UPDATE_SCHEDULE")
    external_subscriptions_resolved_file: str = Field(
        default="external_subscriptions.resolved.json",
        validation_alias="VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED",
    )

    @field_validator("backup_secrets_ssh_key")
    @classmethod
    def normalize_backup_secrets_ssh_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = _strip_wrapping_quotes(value)
        return value or None

    @field_validator("telegram_allowed_user_ids", mode="before")
    @classmethod
    def parse_allowed_user_ids(cls, value: object) -> set[str] | None:
        return _split_csv_or_wildcard(value)

    @field_validator("admin_telegram_ids", mode="before")
    @classmethod
    def parse_id_set(cls, value: object) -> set[str]:
        return _split_csv(value)

    @field_validator("telegram_proxy_url", mode="before")
    @classmethod
    def parse_optional_proxy_url(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("telegram_allowed_chat_id", mode="before")
    @classmethod
    def parse_optional_chat_id(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("default_vless_flow")
    @classmethod
    def strip_default_vless_flow(cls, value: str) -> str:
        return value.strip()

    @field_validator("report_telegram_schedule", "geofiles_update_schedule")
    @classmethod
    def validate_cron_schedule(cls, value: str) -> str:
        return validate_cron_expression(value)

    @field_validator("subscription_domain")
    @classmethod
    def strip_subscription_domain(cls, value: str) -> str:
        value = value.strip().removeprefix("https://").removeprefix("http://").strip("/")
        if not value:
            raise ValueError("subscription domain must not be empty")
        return value

    @field_validator("subscription_route")
    @classmethod
    def normalize_subscription_route_value(cls, value: str) -> str:
        return normalize_subscription_route(value)

    @field_validator("subscription_legacy_routes", mode="before")
    @classmethod
    def normalize_subscription_legacy_routes_value(cls, value: object) -> list[str]:
        return normalize_subscription_routes(value)

    @property
    def public_subscription_base_url(self) -> str:
        return build_public_subscription_base_url(
            self.subscription_domain,
            self.subscription_port,
            self.subscription_route,
        )

    @property
    def admin_prefix(self) -> str:
        public_routes = (self.subscription_route, *self.subscription_legacy_routes)
        prefix = self.admin_path
        if prefix != "/admin":
            if any(route.startswith(f"{prefix}/") or f"{prefix}/".startswith(route) for route in public_routes):
                raise ValueError("VPN_ADMIN_PATH overlaps a subscription route")
            return prefix
        public_roots = {route.split("/")[1] for route in public_routes}
        suffix = 2
        while prefix[1:] in public_roots:
            prefix = f"/admin-{suffix}"
            suffix += 1
        return prefix

    @field_validator("admin_path")
    @classmethod
    def normalize_admin_path(cls, value: str) -> str:
        path = value.strip().strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", path):
            raise ValueError("VPN_ADMIN_PATH requires slash-separated letters, digits, hyphens or underscores")
        if path.split("/")[0] in {"health", "backup", "catalog", "docs", "redoc", "openapi"}:
            raise ValueError("VPN_ADMIN_PATH overlaps an application route")
        return f"/{path}"

    @property
    def external_subscriptions_resolved_path(self) -> Path:
        path = Path(self.external_subscriptions_resolved_file)
        return path if path.is_absolute() else self.data_file.parent / path

    @property
    def admin_sessions_path(self) -> Path:
        return self.data_file.parent / self.admin_sessions_file
