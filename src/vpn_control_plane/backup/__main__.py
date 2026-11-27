from __future__ import annotations

import argparse
import sys
import tarfile
from pathlib import Path

from vpn_control_plane.backup.data import restore_data_backup, write_data_backup
from vpn_control_plane.backup.secrets import BACKUP_SECRETS_ENV_KEY, write_encrypted_env_backup
from vpn_control_plane.data import ControlPlaneStore, StateValidationError


def main() -> None:
    parser = argparse.ArgumentParser(description="Create and restore VPN control-plane backups.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    data_parser = subparsers.add_parser("data", help="Create a control-plane JSON data backup.")
    data_parser.add_argument("--data-file", type=Path, required=True)
    data_parser.add_argument("--output", type=Path, required=True)

    restore_parser = subparsers.add_parser("restore", help="Restore control-plane state from stdin.")
    restore_parser.add_argument("--data-file", type=Path, required=True)
    restore_parser.add_argument("--raw-json", action="store_true", help="Read raw JSON instead of a tar.gz archive.")

    secrets_parser = subparsers.add_parser("secrets", help="Create an encrypted .env secrets backup when configured.")
    secrets_parser.add_argument("--env-file", type=Path, required=True)
    secrets_parser.add_argument("--output", type=Path, required=True)

    args = parser.parse_args()
    if args.command == "data":
        output_path = write_data_backup(args.data_file, args.output)
        print(output_path)
        return

    if args.command == "restore":
        try:
            revision = restore_data_backup(
                ControlPlaneStore(args.data_file), sys.stdin.buffer.read(), raw_json=args.raw_json
            )
        except StateValidationError:
            restore_parser.error("backup configuration is invalid or the state file could not be read")
        except (ValueError, KeyError, tarfile.TarError, EOFError):
            restore_parser.error("backup must contain a valid data.json")
        print(f"Current configuration revision: {revision.id}")
        return

    secrets_output_path = write_encrypted_env_backup(args.env_file, args.output)
    if secrets_output_path is None:
        print(f"Skipped secrets backup: {BACKUP_SECRETS_ENV_KEY} is not configured")
        return
    print(secrets_output_path)


if __name__ == "__main__":
    main()
