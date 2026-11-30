"""Names and dependencies in a database's ordered changelog."""

import argparse
import re
from functools import cache
from pathlib import Path
from typing import Literal

from vpn_control_plane.db.locking import directory_lock

Database = Literal["control-plane", "admin-sessions"]
CHANGELOG = Path(__file__).with_name("changelog")


@cache
def migration_ids(database: Database) -> tuple[str, ...]:
    files = sorted(p for p in (CHANGELOG / database).iterdir() if p.suffix in (".sql", ".py"))
    for number, path in enumerate(files, 1):
        if not re.fullmatch(rf"{number:03d}-[a-z0-9]+(?:-[a-z0-9]+)*", path.stem):
            raise ValueError(f"{database}: invalid migration name or sequence at {path.name}")
    return tuple(path.stem for path in files)


def new_migration(database: Database, name: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("use a lowercase kebab-case migration name")
    with directory_lock(CHANGELOG / database, exclusive=True):
        migration_ids.cache_clear()
        ids = migration_ids(database)
        path = CHANGELOG / database / f"{len(ids) + 1:03d}-{name}.sql"
        with path.open("x", encoding="utf-8") as output:
            output.write(f"-- depends: {ids[-1]}\n\n")
        migration_ids.cache_clear()
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create the next SQL migration")
    parser.add_argument("database", choices=("control-plane", "admin-sessions"))
    parser.add_argument("name")
    args = parser.parse_args()
    try:
        print(new_migration(args.database, args.name))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
