from __future__ import annotations

from pathlib import Path

from vpn_control_plane.config import Settings


def test_settings_strip_wrapping_quotes_from_id_sets_and_wildcard() -> None:
    settings = Settings.model_validate(
        {
            "VPN_TELEGRAM_ADMIN_IDS": '"123,456"',
            "VPN_TELEGRAM_ALLOWED_USER_IDS": '"*"',
        }
    )

    assert settings.admin_telegram_ids == {"123", "456"}
    assert settings.telegram_allowed_user_ids is None


def test_settings_strip_wrapping_quotes_from_backup_ssh_key() -> None:
    settings = Settings.model_validate(
        {
            "VPN_TELEGRAM_ADMIN_IDS": "1",
            "BACKUP_SECRETS_SSH_KEY": '"ssh-ed25519 AAAATEST backup"',
        }
    )

    assert settings.backup_secrets_ssh_key == "ssh-ed25519 AAAATEST backup"


def test_settings_parse_report_telegram_schedule() -> None:
    settings = Settings.model_validate(
        {
            "VPN_TELEGRAM_ADMIN_IDS": "1",
            "REPORT_TELEGRAM_ENABLED": "true",
            "REPORT_TELEGRAM_SCHEDULE": "*/30 * * * *",
        }
    )

    assert settings.report_telegram_enabled is True
    assert settings.report_telegram_schedule == "*/30 * * * *"


def test_settings_parse_geofiles_update_schedule() -> None:
    settings = Settings.model_validate(
        {
            "VPN_TELEGRAM_ADMIN_IDS": "1",
            "GEOFILES_UPDATE_ENABLED": "true",
            "GEOFILES_UPDATE_SCHEDULE": "15 4 * * 1",
        }
    )

    assert settings.geofiles_update_enabled is True
    assert settings.geofiles_update_schedule == "15 4 * * 1"


def test_settings_telegram_proxy_url_is_optional_and_secret() -> None:
    base = {"VPN_TELEGRAM_ADMIN_IDS": "1"}

    assert Settings.model_validate({**base, "VPN_TELEGRAM_PROXY_URL": ""}).telegram_proxy_url is None

    settings = Settings.model_validate({**base, "VPN_TELEGRAM_PROXY_URL": "socks5://user:p4ss@proxy.test:1080"})

    assert settings.telegram_proxy_url is not None
    assert settings.telegram_proxy_url.get_secret_value() == "socks5://user:p4ss@proxy.test:1080"
    assert "p4ss" not in repr(settings)


def test_settings_default_to_sqlite_without_environment_service_credentials() -> None:
    settings = Settings(_env_file=None)

    assert settings.data_file == Path("data/control-plane.db")
    assert settings.admin_telegram_ids == set()
