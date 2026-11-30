from __future__ import annotations

import argparse
import os
import sqlite3
import tempfile
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path
from typing import TypedDict

from dotenv import dotenv_values

from vpn_control_plane.data.configuration import RawConfiguration, same_configuration
from vpn_control_plane.data.files import fsync_directory
from vpn_control_plane.data.legacy import LegacyRevision, normalize_legacy_configuration, read_legacy_history
from vpn_control_plane.data.legacy import MigrationError as MigrationError
from vpn_control_plane.data.legacy_cache import import_legacy_feed_cache
from vpn_control_plane.data.legacy_identity import LegacyIdentities, LegacyRestoreIdentities
from vpn_control_plane.data.models import ControlPlaneState
from vpn_control_plane.data.revisions import ConfigurationRevision
from vpn_control_plane.data.store import ControlPlaneStore, RecordOrigins
from vpn_control_plane.external_subscriptions.cache import ResolvedInboundsStore

ADMIN_SESSIONS_FILE = "admin-sessions.sqlite3"
EXTERNAL_SUBSCRIPTIONS_RESOLVED_FILE = "external_subscriptions.resolved.json"


@dataclass(frozen=True)
class MigrationReport:
    revision: int
    revisions_imported: int
    clients: int
    nodes: int
    feeds: int
    cached_feeds: int
    already_present: bool = False


def migrate_data(
    source: Path,
    destination: Path,
    *,
    key: str | None = None,
    environment: Mapping[str, str] | None = None,
    cache: Path | None = None,
    dry_run: bool = False,
    initialize: bool = False,
) -> MigrationReport:
    """Import a stopped service's JSON history into a separate SQLite file."""
    env = _environment() if environment is None else environment
    token_salt = env.get("VPN_SUBSCRIPTION_TOKEN_SALT")
    legacy = read_legacy_history(source, single_revision=initialize)
    if cache is not None and not cache.is_file():
        raise MigrationError("requested legacy feed cache is not a file")
    revisions = []
    identities = LegacyIdentities()
    for entry in legacy.revisions:
        try:
            raw = normalize_legacy_configuration(
                entry.raw, env, token_salt=token_salt, identities=identities, revision_id=entry.revision.id
            )
        except MigrationError as exc:
            raise MigrationError(f"revision {entry.revision.id}: {exc}") from None
        revisions.append(LegacyRevision(raw, entry.revision, entry.application))

    return _install_database(
        destination,
        key=key,
        environment=env,
        revisions=revisions,
        legacy_source=legacy.source if not initialize else None,
        dry_run=dry_run,
        import_cache=lambda staged: import_legacy_feed_cache(staged, _cache_path(legacy.source, cache, env), legacy),
    )


def initialize_storage(
    destination: Path,
    *,
    raw: RawConfiguration | None = None,
    key: str | None = None,
    environment: Mapping[str, str] | None = None,
    dry_run: bool = False,
) -> MigrationReport:
    """Create the initial database, optionally from a legacy-shaped seed."""
    env = _environment() if environment is None else environment
    revisions = []
    if raw is not None:
        normalized = normalize_legacy_configuration(raw, env, token_salt=env.get("VPN_SUBSCRIPTION_TOKEN_SALT"))
        revisions.append(
            LegacyRevision(normalized, ConfigurationRevision(1, datetime.now(UTC), "Система", "Исходная конфигурация"))
        )
    return _install_database(destination, key=key, environment=env, revisions=revisions, dry_run=dry_run)


def restore_legacy_configuration(
    store: ControlPlaneStore, raw: RawConfiguration, *, environment: Mapping[str, str] | None = None
) -> ConfigurationRevision:
    env = _environment() if environment is None else environment
    if not store.data_file.is_file():
        normalize_legacy_configuration(raw, env, token_salt=env.get("VPN_SUBSCRIPTION_TOKEN_SALT"))

    def prepare(
        current: ControlPlaneState | None, salt: str | None, origins: RecordOrigins, revision_id: int
    ) -> RawConfiguration:
        return normalize_legacy_configuration(
            raw,
            env,
            token_salt=salt,
            identities=LegacyRestoreIdentities(current, origins),
            revision_id=revision_id,
        )

    return store.restore(prepare=prepare, **_legacy_service_credentials(env))


class _LegacyServiceCredentials(TypedDict):
    telegram_token: str | None
    backup_token: str | None


def _legacy_service_credentials(environment: Mapping[str, str]) -> _LegacyServiceCredentials:
    return {
        "telegram_token": environment.get("VPN_TELEGRAM_BOT_TOKEN") or None,
        "backup_token": environment.get("BACKUP_HTTP_TOKEN") or None,
    }


def _install_database(
    destination: Path,
    *,
    key: str | None,
    environment: Mapping[str, str],
    revisions: list[LegacyRevision],
    dry_run: bool,
    legacy_source: Path | None = None,
    import_cache: Callable[[ResolvedInboundsStore], int] | None = None,
) -> MigrationReport:
    key = key if key is not None else environment.get("VPN_STORAGE_KEY")
    token_salt = environment.get("VPN_SUBSCRIPTION_TOKEN_SALT", "")
    if destination.is_symlink():
        raise MigrationError("destination must be a regular SQLite database")
    if not dry_run:
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    temp_parent = None if dry_run else destination.parent
    with tempfile.TemporaryDirectory(prefix=".sqlite-import-", dir=temp_parent) as working_directory:
        staging = Path(working_directory)
        staged_path = staging / "control-plane.db"
        staged_path.touch(mode=0o600)
        staged = ControlPlaneStore(staged_path, key=key, token_salt=token_salt)
        for entry in revisions:
            try:
                staged.import_revision(entry.raw, entry.revision, application=entry.application)
            except (ValueError, OverflowError, sqlite3.IntegrityError):
                raise MigrationError(
                    f"revision {entry.revision.id}: SQLite configuration constraints rejected it"
                ) from None
        if not revisions:
            staged.initialize()
        staged.set_service_credentials(**_legacy_service_credentials(environment))
        cached_feeds = import_cache(ResolvedInboundsStore(staged)) if import_cache else 0
        staged.verify_ready()
        snapshot = staged.snapshot()
        report = MigrationReport(
            revision=snapshot.revision.id,
            revisions_imported=len(revisions),
            clients=len(snapshot.raw["clients"]),
            nodes=len(snapshot.raw["nodes"]),
            feeds=len(snapshot.raw["externalSubscriptions"]),
            cached_feeds=cached_feeds,
        )
        _finalize_sqlite_file(staged_path)

        if destination.exists():
            return _report_existing(destination, staging, key, token_salt, revisions, report)
        if legacy_source is not None:
            _copy_sessions(legacy_source.parent, destination, environment, dry_run=dry_run)
        if dry_run:
            return report
        try:
            os.link(staged_path, destination)
        except FileExistsError:
            if destination.is_symlink():
                raise MigrationError("destination must be a regular SQLite database") from None
            return _report_existing(destination, staging, key, token_salt, revisions, report)
        fsync_directory(destination.parent)
        return report


def _report_existing(
    destination: Path,
    staging: Path,
    key: str | None,
    token_salt: str,
    revisions: list[LegacyRevision],
    report: MigrationReport,
) -> MigrationReport:
    try:
        # Compare an older installation using a staged upgrade, leaving it alone until service startup.
        installed = destination
        with closing(sqlite3.connect(destination.absolute().as_uri() + "?mode=ro", uri=True)) as source:
            if source.execute("PRAGMA user_version").fetchone()[0] == 1:
                installed = staging / "installed.db"
                installed.touch(mode=0o600)
                with closing(sqlite3.connect(installed)) as copy:
                    source.backup(copy)
        store = ControlPlaneStore(installed, key=key, token_salt=token_salt)
        if installed != destination:
            store.verify_ready()
        if revisions and (store.token_salt or "") != token_salt:
            raise MigrationError("installed database uses a different public subscription token salt")
        for entry in revisions:
            existing = store.read_revision(entry.revision.id)
            if (
                existing is None
                or existing.revision != entry.revision
                or not same_configuration(existing.raw, entry.raw)
            ):
                raise MigrationError(f"installed database differs from source at revision {entry.revision.id}")
        active_revision = store.snapshot().revision.id
    except MigrationError:
        raise
    except (OSError, ValueError, sqlite3.Error):
        raise MigrationError("destination already exists and does not match the installation") from None
    return replace(report, revision=active_revision, already_present=True)


def _finalize_sqlite_file(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db:
        if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise MigrationError("could not finalize the SQLite journal")
        if (
            db.execute("PRAGMA integrity_check").fetchone() != ("ok",)
            or db.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise MigrationError("imported database did not pass SQLite integrity checks")
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def _copy_sessions(source: Path, storage: Path, environment: Mapping[str, str], *, dry_run: bool) -> None:
    destination = storage.parent
    relative = Path(environment.get("VPN_ADMIN_SESSIONS_FILE") or ADMIN_SESSIONS_FILE)
    if relative.is_absolute():
        return
    if relative == Path(".") or ".." in relative.parts:
        raise MigrationError("session database path must stay within the data directory")
    original_path, destination_path = source / relative, destination / relative
    if destination_path == storage:
        raise MigrationError("session database path conflicts with the destination for configuration")
    if source.resolve() == destination.resolve():
        return
    if not original_path.is_file():
        return
    for parent in (destination_path, *destination_path.parents):
        if parent == destination:
            break
        if parent.is_symlink():
            raise MigrationError("destination session database path contains a symbolic link")
    if not dry_run:
        destination_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with (
            closing(sqlite3.connect(original_path.resolve().as_uri() + "?mode=ro", uri=True)) as original,
            tempfile.TemporaryDirectory(
                prefix=".sessions-import-", dir=None if dry_run else destination_path.parent
            ) as directory,
        ):
            temp = Path(directory) / destination_path.name
            temp.touch(mode=0o600)
            with closing(sqlite3.connect(temp)) as copy:
                original.backup(copy)
            _finalize_sqlite_file(temp)
            if dry_run:
                if destination_path.exists():
                    _check_existing_sessions(temp, destination_path)
                return
            try:
                os.link(temp, destination_path)
            except FileExistsError:
                _check_existing_sessions(temp, destination_path)
            fsync_directory(destination_path.parent)
    except sqlite3.Error:
        raise MigrationError("could not migrate the legacy session database") from None


def _check_existing_sessions(original: Path, destination: Path) -> None:
    if destination.is_symlink():
        raise MigrationError("destination session database path contains a symbolic link")
    with (
        closing(sqlite3.connect(original.resolve().as_uri() + "?mode=ro", uri=True)) as first,
        closing(sqlite3.connect(destination.resolve().as_uri() + "?mode=ro", uri=True)) as second,
    ):
        if any(a != b for a, b in zip_longest(first.iterdump(), second.iterdump())):
            raise MigrationError("existing session database differs from the source")


def _cache_path(source: Path, cache: Path | None, environment: Mapping[str, str]) -> Path:
    if cache is not None:
        return cache
    return source.parent / (
        environment.get("VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED") or EXTERNAL_SUBSCRIPTIONS_RESOLVED_FILE
    )


def _environment(env_file: Path = Path(".env")) -> dict[str, str]:
    values = {name: value for name, value in dotenv_values(env_file).items() if value is not None}
    return {**values, **os.environ}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate and import stopped JSON storage into a separate SQLite database."
    )
    parser.add_argument("--source", type=Path, help="Legacy JSON file or numbered revision directory")
    parser.add_argument("--destination", type=Path, required=True, help="Destination SQLite file")
    parser.add_argument(
        "--initialize", action="store_true", help="Create a fresh database, optionally from one seed JSON"
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate the import without installing the database")
    parser.add_argument("--cache", type=Path, help="Legacy feed cache override")
    parser.add_argument("--env-file", type=Path, default=Path(".env"), help="Environment file (defaults to .env)")
    args = parser.parse_args()
    if args.source is None and not args.initialize:
        parser.error("provide --source or --initialize")
    try:
        environment = _environment(args.env_file)
        if args.source is None:
            report = initialize_storage(args.destination, environment=environment, dry_run=args.dry_run)
        else:
            report = migrate_data(
                args.source,
                args.destination,
                environment=environment,
                cache=args.cache,
                dry_run=args.dry_run,
                initialize=args.initialize,
            )
    except OSError as exc:
        parser.error(exc.strerror or "could not access the migration files")
    except (ValueError, sqlite3.Error) as exc:
        parser.error(str(exc) if isinstance(exc, MigrationError) else "could not initialize or validate SQLite storage")

    action = (
        "Validation complete"
        if args.dry_run
        else "Database already installed"
        if report.already_present
        else "Imported"
    )
    print(f"{action}. Current configuration revision: {report.revision}")
    print(
        f"Source revisions: {report.revisions_imported}, clients: {report.clients}, nodes: {report.nodes}, "
        f"feeds: {report.feeds}, imported feed caches: {report.cached_feeds}"
    )


if __name__ == "__main__":
    main()
