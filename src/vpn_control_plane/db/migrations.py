from __future__ import annotations

import hmac
import os
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from yoyo import get_backend, read_migrations  # type: ignore[import-untyped]
from yoyo.exceptions import BadMigration, LockTimeout, MigrationConflict  # type: ignore[import-untyped]

from vpn_control_plane.data.files import fsync_directory
from vpn_control_plane.data.secrets import Cipher
from vpn_control_plane.db.changelog import CHANGELOG, Database, migration_ids
from vpn_control_plane.db.legacy_snapshots import migration_cipher
from vpn_control_plane.db.locking import directory_lock

# Yoyo resolves dependency IDs ("001-init") through a process-global registry.
_yoyo_lock = threading.Lock()


@dataclass(frozen=True)
class Status:
    applied: tuple[str, ...]
    pending: tuple[str, ...]
    legacy: bool = False
    missing: bool = False

    @property
    def current(self) -> bool:
        return not (self.legacy or self.missing or self.pending)


def connect(path: Path, *, write: bool = False) -> sqlite3.Connection:
    if path.is_symlink():
        raise ValueError(f"{path}: expected a regular database file")
    mode = "rw" if write else "ro"
    return sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True, isolation_level=None, timeout=15)


def _schema(db: sqlite3.Connection) -> dict[str, str]:
    return {
        name: re.sub(r"\s+", "", sql)
        for name, sql in db.execute(
            """SELECT name,sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' AND sql IS NOT NULL
               AND tbl_name NOT IN ('_yoyo_log','_yoyo_version','_yoyo_migration','yoyo_lock')"""
        )
    }


@cache
def _legacy_schema(database: Database, version: int) -> dict[str, str]:
    # Compare a pre-Yoyo file with the schema actually built by that release's steps.
    count = version if database == "control-plane" else 1
    with TemporaryDirectory() as tmp:
        reference = Path(tmp) / "reference.db"
        with _yoyo_lock, get_backend("sqlite:///" + quote(str(reference), safe="/")) as backend:
            steps = read_migrations(str(CHANGELOG / database))[:count]
            backend.apply_migrations(steps)
        with closing(connect(reference)) as db:
            return _schema(db)


def journal(db: sqlite3.Connection) -> tuple[str, ...]:
    return tuple(row[0] for row in db.execute("SELECT migration_id FROM _yoyo_migration ORDER BY migration_id"))


def inspect_database(db: sqlite3.Connection, database: Database) -> Status:
    ids = migration_ids(database)
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='_yoyo_migration'").fetchone():
        applied = journal(db)
        if applied != ids[: len(applied)]:
            raise ValueError(f"{database}: unknown migrations or incomplete history")
        return Status(applied, ids[len(applied) :])
    version = db.execute("PRAGMA user_version").fetchone()[0]
    supported = (1, 2, 3) if database == "control-plane" else (0,)
    if version not in supported or _schema(db) != _legacy_schema(database, version):
        raise ValueError(f"{database}: unsupported SQLite schema version {version} or unexpected tables")
    adopted = version if database == "control-plane" else 1
    return Status(ids[:adopted], ids[adopted:], legacy=True)


def status(path: Path, database: Database) -> Status:
    if not path.exists() and not path.is_symlink():
        return Status((), migration_ids(database), missing=True)
    with directory_lock(path.parent, exclusive=False), closing(connect(path)) as db:
        return inspect_database(db, database)


def check_key(db: sqlite3.Connection, cipher: Cipher) -> None:
    row = db.execute("SELECT key_fingerprint FROM service_settings WHERE id=1").fetchone()
    if row is None or not hmac.compare_digest(row[0], cipher.fingerprint("storage-key-check/v1")):
        raise ValueError("storage key does not match the database")


def _apply(path: Path, database: Database, before: Status, cipher: Cipher | None) -> None:
    token = migration_cipher.set(cipher) if cipher is not None else None
    try:
        with _yoyo_lock, get_backend("sqlite:///" + quote(str(path.absolute()), safe="/")) as backend:
            steps = read_migrations(str(CHANGELOG / database))
            with backend.lock():
                if before.legacy:
                    backend.mark_migrations(steps[: len(before.applied)])
                backend.apply_migrations(backend.to_apply(steps))
                if journal(backend.connection) != migration_ids(database):
                    raise ValueError(f"{database}: migration journal did not reach the target")
    except (BadMigration, MigrationConflict, LockTimeout) as exc:
        raise ValueError(f"{database}: Yoyo could not apply the changelog") from exc
    finally:
        if token is not None:
            migration_cipher.reset(token)


def validate_file(path: Path) -> None:
    with closing(connect(path, write=True)) as db:
        if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise ValueError("could not finalize the SQLite journal")
        if (
            db.execute("PRAGMA integrity_check").fetchone() != ("ok",)
            or db.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("database integrity check failed")
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


@contextmanager
def candidate_file(path: Path) -> Iterator[Path]:
    with TemporaryDirectory(prefix=".db-migrate-", dir=path.parent) as tmp:
        candidate = Path(tmp) / "candidate.db"
        candidate.touch(mode=0o600)
        yield candidate
        validate_file(candidate)
        for suffix in ("-wal", "-shm", "-journal"):
            if os.path.lexists(str(path) + suffix):
                raise ValueError(
                    f"{path}: close SQLite writers and checkpoint the journal before replacing the database"
                )
        os.replace(candidate, path)
        fsync_directory(path.parent)


def create_schema(path: Path, database: Database, cipher: Cipher | None = None) -> None:
    _apply(path, database, Status((), migration_ids(database), missing=True), cipher)


def migrate(
    path: Path,
    database: Database,
    *,
    cipher: Cipher | None = None,
    verify: Callable[[Path], None] | None = None,
    private_copy: bool = False,
) -> None:
    """Upgrade a stopped database. Restore supplies its own private candidate."""
    with directory_lock(path.parent, exclusive=True):
        if not path.exists() and not path.is_symlink() and database == "admin-sessions":
            with candidate_file(path) as candidate:
                create_schema(candidate, database)
            return
        # A writable handle can recover a hot rollback journal left by an interrupted writer.
        with closing(connect(path, write=True)) as source:
            before = inspect_database(source, database)
            if cipher is not None:
                check_key(source, cipher)
        if private_copy:
            if not before.current:
                _apply(path, database, before, cipher)
            if verify is not None:
                verify(path)
            return
        if before.current:
            return
        with candidate_file(path) as candidate:
            with closing(connect(path)) as source, closing(connect(candidate, write=True)) as dest:
                source.backup(dest)
            _apply(candidate, database, before, cipher)
            if verify is not None:
                verify(candidate)
