from __future__ import annotations

import argparse
import sqlite3
import sys
import tarfile
from pathlib import Path

from vpn_control_plane.backup.data import restore_data_backup, write_data_backup
from vpn_control_plane.backup.secrets import BACKUP_SECRETS_ENV_KEY, write_encrypted_env_backup
from vpn_control_plane.config import Settings
from vpn_control_plane.data import ControlPlaneStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Create and restore VPN control-plane backups.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    data_parser = subparsers.add_parser("data", help="Create a complete, consistent SQLite backup.")
    data_parser.add_argument("--output", type=Path, required=True)

    restore_parser = subparsers.add_parser(
        "restore", help="Restore a SQLite backup, legacy JSON or archive from stdin."
    )
    restore_parser.add_argument(
        "--offline", action="store_true", help="Confirm the service and other writers are stopped."
    )

    secrets_parser = subparsers.add_parser("secrets", help="Create an encrypted .env secrets backup when configured.")
    secrets_parser.add_argument("--env-file", type=Path, required=True)
    secrets_parser.add_argument("--output", type=Path, required=True)

    args = parser.parse_args()
    if args.command == "secrets":
        secrets_output = write_encrypted_env_backup(args.env_file, args.output)
        if secrets_output is None:
            print(f"Skipped secrets backup: {BACKUP_SECRETS_ENV_KEY} is not configured")
        else:
            print(secrets_output)
        return

    settings = Settings()
    if args.command == "data":
        try:
            print(write_data_backup(ControlPlaneStore.from_settings(settings), args.output))
        except (OSError, ValueError, sqlite3.Error) as exc:
            data_parser.error(str(exc))
        return

    try:
        revision = restore_data_backup(settings, sys.stdin.buffer, offline=args.offline)
    except (KeyError, tarfile.TarError, EOFError):
        restore_parser.error("backup must be SQLite, valid JSON or an archive containing data.json")
    except (OSError, ValueError, sqlite3.Error) as exc:
        restore_parser.error(str(exc))
    if revision is None:
        print(f"Restored database at {settings.data_file}")
    else:
        print(f"Current configuration revision: {revision.id}")


if __name__ == "__main__":
    main()
