import argparse
import sqlite3
from pathlib import Path

from cryptography.fernet import InvalidToken

from vpn_control_plane.config import Settings
from vpn_control_plane.data.store import ControlPlaneStore
from vpn_control_plane.db import migrations
from vpn_control_plane.db.changelog import Database


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect or apply control-plane SQLite migrations")
    parser.add_argument("command", choices=("status", "migrate"))
    args = parser.parse_args()
    settings = Settings()
    failed = False
    paths: dict[Database, Path] = {"control-plane": settings.data_file, "admin-sessions": settings.admin_sessions_path}
    for database, path in paths.items():
        try:
            before = migrations.status(path, database)
            if args.command == "migrate":
                if database == "control-plane":
                    if before.missing:
                        raise ValueError("database is missing: run make init")
                    ControlPlaneStore.from_settings(settings).migrate_schema()
                elif not before.missing or settings.admin_password_hash:
                    migrations.migrate(path, database)
                else:
                    print(f"{database}: disabled")
                    continue
                before = migrations.status(path, database)
            applied = ", ".join(before.applied) or "none"
            pending = ", ".join(before.pending) or "none"
            state = "missing" if before.missing else "pre-Yoyo" if before.legacy else "Yoyo"
            print(f"{database} ({state}): applied [{applied}], pending [{pending}]")
        except (OSError, ValueError, InvalidToken, sqlite3.Error) as exc:
            print(f"{database}: {exc}")
            failed = True
    raise SystemExit(int(failed))


if __name__ == "__main__":
    main()
