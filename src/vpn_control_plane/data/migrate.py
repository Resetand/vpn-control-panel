from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path

from vpn_control_plane.data.configuration import RawConfiguration, same_configuration
from vpn_control_plane.data.files import RevisionFiles, encode_json, fsync_directory, write_atomic
from vpn_control_plane.external_subscriptions.cache import migrate_legacy_feed_cache

ADMIN_SESSIONS_FILE = Path("admin-sessions.sqlite3")
EXTERNAL_SUBSCRIPTIONS_RESOLVED_FILE = Path("external_subscriptions.resolved.json")
REVISION_NAME = re.compile(r"([1-9][0-9]*)\.json")


class MigrationError(ValueError):
    pass


def migrate_data(
    source: Path,
    destination: Path,
    *,
    admin_sessions_file: Path = ADMIN_SESSIONS_FILE,
    external_subscriptions_resolved_file: Path = EXTERNAL_SUBSCRIPTIONS_RESOLVED_FILE,
) -> int:
    """Import a stopped legacy service's state and return the destination's current revision."""
    legacy_history = source.with_name(f".{source.name}.history")
    files = RevisionFiles(destination)
    if legacy_history.resolve() == destination.resolve() or files.history.is_symlink():
        raise MigrationError("destination must have its own revision storage")

    with files.locked():
        current_id = files.current_id()
        if current_id is None and files.current.exists():
            raise MigrationError(f"{files.current}: existing configuration file")

        try:
            history_entries = list(legacy_history.iterdir())
        except FileNotFoundError:
            history_entries = []
        revision_id = 0
        for revision_id, (raw, metadata) in enumerate(_legacy_revisions(source, history_entries), start=1):
            if current_id is not None and revision_id > current_id:
                raise MigrationError(f"{files.current}: existing configuration history does not match the source")
            _import_json(files.path(revision_id), raw, check_only=current_id is not None, mode=0o400)
            _import_json(files.metadata_path(revision_id), metadata, check_only=current_id is not None)
        if current_id is not None:
            return current_id

        _check_destination_history(files, revision_id)
        for receipt in history_entries:
            match = re.fullmatch(r"apply-([1-9][0-9]*)", receipt.name)
            if match and int(match[1]) <= revision_id:
                _import_bytes(files.history / receipt.name, receipt.read_bytes())

        if paths := _sidecar_paths(source.parent, destination, admin_sessions_file):
            _import_database(*paths)
        if paths := _sidecar_paths(source.parent, destination, external_subscriptions_resolved_file):
            old_cache, new_cache = paths
            config = _parse_object(source.read_bytes(), source)
            content = migrate_legacy_feed_cache(
                old_cache.read_bytes(),
                config.get("externalSubscriptions", config.get("external_subscriptions")),
                config_mtime=source.stat().st_mtime,
                cache_mtime=old_cache.stat().st_mtime,
            )
            _import_bytes(new_cache, content)
        files.activate(revision_id, replace=False)
        return revision_id


def _legacy_revisions(source: Path, history_entries: list[Path]) -> Iterator[tuple[RawConfiguration, RawConfiguration]]:
    with source.open("rb") as current:
        raw = _parse_object(current.read(), source)
        changed_at = datetime.fromtimestamp(os.fstat(current.fileno()).st_mtime, UTC)
    revisions = {
        int(match[1]): snapshot for snapshot in history_entries if (match := REVISION_NAME.fullmatch(snapshot.name))
    }
    pending_path = next((entry for entry in history_entries if entry.name == "pending"), None)
    revision_id = 0
    latest: RawConfiguration | None = None
    for revision_id, (stored_id, revision_path) in enumerate(sorted(revisions.items()), start=1):
        if stored_id != revision_id:
            raise MigrationError(f"{revision_path.parent}: configuration history is missing revision {revision_id}")
        latest, metadata = _read_legacy_revision(revision_path)
        if metadata["id"] != revision_id:
            raise MigrationError(f"{revision_path}: revision ID does not match the file name")
        yield latest, metadata
    if pending_path is not None:
        pending, metadata = _read_legacy_revision(pending_path)
        if same_configuration(raw, pending):
            if metadata["id"] != revision_id + 1:
                raise MigrationError(f"{pending_path}: pending revision ID does not follow the history")
            yield pending, metadata
            return
    if latest is None or not same_configuration(raw, latest):
        actor, description = (
            ("Внешнее изменение", "Файл конфигурации изменён вручную")
            if latest is not None
            else ("Система", "Исходная конфигурация")
        )
        yield (
            raw,
            {
                "id": revision_id + 1,
                "created_at": changed_at.isoformat(),
                "actor": actor,
                "description": description,
            },
        )


def _read_legacy_revision(path: Path) -> tuple[RawConfiguration, RawConfiguration]:
    metadata = _parse_object(path.read_bytes(), path)
    raw = metadata.pop("raw", None)
    if (
        not isinstance(raw, dict)
        or type(metadata.get("id")) is not int
        or any(not isinstance(metadata.get(field), str) for field in ("created_at", "actor", "description"))
    ):
        raise MigrationError(f"{path}: invalid configuration revision")
    try:
        datetime.fromisoformat(metadata["created_at"])
    except ValueError:
        raise MigrationError(f"{path}: invalid revision creation date") from None
    return raw, {field: metadata[field] for field in ("id", "created_at", "actor", "description")}


def _parse_object(content: bytes, path: Path) -> RawConfiguration:
    try:
        value = json.loads(content.decode("utf-8"))
    except ValueError:
        raise MigrationError(f"{path}: expected a JSON object") from None
    if not isinstance(value, dict):
        raise MigrationError(f"{path}: expected a JSON object")
    return value


def _check_destination_history(files: RevisionFiles, revision_id: int) -> None:
    for directory in (files.directory, files.history):
        for path in directory.iterdir():
            match = REVISION_NAME.fullmatch(path.name)
            if match and int(match[1]) > revision_id:
                raise MigrationError(f"{path}: conflicts with the configuration history being migrated")
    index = files.history / "index.sqlite3"
    if index.exists() or index.is_symlink():
        raise MigrationError(f"{index}: existing configuration index")


def _import_json(path: Path, value: RawConfiguration, *, check_only: bool, mode: int = 0o600) -> None:
    if path.is_symlink():
        raise MigrationError(f"{path}: unexpected symbolic link")
    if path.exists():
        if same_configuration(value, _parse_object(path.read_bytes(), path)):
            return
        raise MigrationError(f"{path}: conflicts with the configuration history being migrated")
    if check_only:
        raise MigrationError(f"{path}: missing revision in the existing configuration history")
    write_atomic(path, encode_json(value), mode=mode, replace=False)


def _import_bytes(path: Path, content: bytes) -> None:
    if path.is_symlink():
        raise MigrationError(f"{path}: unexpected symbolic link")
    if path.exists():
        if path.read_bytes() != content:
            raise MigrationError(f"{path}: conflicts with the file being migrated")
    else:
        write_atomic(path, content, replace=False)


def _sidecar_paths(source: Path, destination: Path, relative: Path) -> tuple[Path, Path] | None:
    # Absolute paths refer to storage outside the relocated directory.
    if relative.is_absolute():
        return None
    if relative == Path(".") or ".." in relative.parts:
        raise MigrationError("sidecar paths must stay within the data directory")
    if relative.parts[0] in (".history", "latest.json") or REVISION_NAME.fullmatch(relative.parts[0]):
        raise MigrationError(f"{relative}: sidecar path conflicts with configuration storage")
    old_path = source / relative
    if not old_path.is_file():
        return None
    new_path = destination
    for part in relative.parts:
        new_path /= part
        if new_path.is_symlink():
            raise MigrationError(f"{new_path}: unexpected symbolic link")
    if new_path.exists() and new_path.samefile(old_path):
        return None
    new_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return old_path, new_path


def _import_database(source: Path, destination: Path) -> None:
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
            if destination.exists():
                with closing(sqlite3.connect(destination.resolve().as_uri() + "?mode=ro", uri=True)) as existing:
                    if any(a != b for a, b in zip_longest(original.iterdump(), existing.iterdump())):
                        raise MigrationError(f"{destination}: conflicts with the database being migrated")
                return
            with tempfile.TemporaryDirectory(prefix=".migration-", dir=destination.parent) as directory:
                temp = Path(directory) / destination.name
                temp.touch(mode=0o600)
                with closing(sqlite3.connect(temp)) as copy:
                    original.backup(copy)
                    copy.execute("PRAGMA journal_mode=DELETE")
                with temp.open("rb") as file:
                    os.fsync(file.fileno())
                os.link(temp, destination)
                fsync_directory(destination.parent)
    except sqlite3.Error:
        raise MigrationError(f"{source}: could not migrate the session database") from None


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate a legacy VPN control-plane configuration directory.")
    parser.add_argument("--source", type=Path, required=True, help="Legacy configuration JSON file")
    parser.add_argument("--destination", type=Path, required=True, help="New data directory")
    parser.add_argument(
        "--admin-sessions-file",
        type=Path,
        default=os.environ.get("VPN_ADMIN_SESSIONS_FILE") or ADMIN_SESSIONS_FILE,
        help="Session database path relative to each data directory (defaults to VPN_ADMIN_SESSIONS_FILE)",
    )
    parser.add_argument(
        "--external-subscriptions-resolved-file",
        type=Path,
        default=os.environ.get("VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED") or EXTERNAL_SUBSCRIPTIONS_RESOLVED_FILE,
        help="Subscription cache path relative to the data directory (defaults to VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED)",
    )
    args = parser.parse_args()
    try:
        revision_id = migrate_data(
            args.source,
            args.destination,
            admin_sessions_file=args.admin_sessions_file,
            external_subscriptions_resolved_file=args.external_subscriptions_resolved_file,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Current configuration revision: {revision_id}")


if __name__ == "__main__":
    main()
