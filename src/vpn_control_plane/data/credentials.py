from __future__ import annotations

import argparse
import getpass
import warnings

from aiogram.utils.token import TokenValidationError, validate_token

from vpn_control_plane.config import Settings
from vpn_control_plane.data import ControlPlaneStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Set the Telegram and HTTP backup tokens using hidden prompts.")
    parser.parse_args()
    settings = Settings()
    if not settings.data_file.is_file():
        parser.error("initialize control-plane storage first")

    try:
        store = ControlPlaneStore.from_settings(settings)
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            telegram_token = getpass.getpass("Telegram bot token (blank disables Telegram): ").strip()
            if telegram_token:
                validate_token(telegram_token)
            backup_token = getpass.getpass("HTTP backup token (blank disables HTTP backup): ").strip()
    except getpass.GetPassWarning:
        parser.error("a terminal with hidden input is required")
    except TokenValidationError:
        parser.error("invalid Telegram bot token")
    except ValueError as exc:
        parser.error(str(exc))

    try:
        store.set_service_credentials(telegram_token=telegram_token or None, backup_token=backup_token or None)
    except ValueError as exc:
        parser.error(str(exc))
    print("Service credentials saved.")


if __name__ == "__main__":
    main()
