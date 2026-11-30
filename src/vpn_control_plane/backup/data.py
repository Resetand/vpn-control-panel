from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tarfile
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO

from cryptography.fernet import InvalidToken

from vpn_control_plane.config import Settings
from vpn_control_plane.data import ConfigurationRevision, ControlPlaneStore
from vpn_control_plane.data.files import fsync_directory
from vpn_control_plane.data.migrate import restore_legacy_configuration

DATA_BACKUP_FILE_NAME = "vpn-control-plane.db"
BACKUP_DATA_FILE_NAME = "control-plane.db"
_SQLITE_HEADER = b"SQLite format 3\x00"


def write_data_backup(store: ControlPlaneStore, output_path: Path) -> Path:
    output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    store.online_backup(output_path)
    return output_path


def restore_data_backup(settings: Settings, backup: BinaryIO, *, offline: bool = False) -> ConfigurationRevision | None:
    prefix = backup.read(len(_SQLITE_HEADER))
    if prefix == _SQLITE_HEADER:
        if not offline:
            raise ValueError("stop the control plane and all writers before restoring a SQLite backup")
        _restore_sqlite_backup(settings, backup)
        return None

    content = prefix + backup.read()
    if content.startswith(b"\x1f\x8b"):
        with tarfile.open(fileobj=BytesIO(content), mode="r:gz") as archive:
            member = archive.getmember("data.json")
            if not member.isfile():
                raise ValueError("data.json in the archive must be a regular file")
            source = archive.extractfile(member)
            assert source is not None
            with source:
                content = source.read()

    raw = json.loads(content)
    if not isinstance(raw, dict):
        raise ValueError("expected a JSON object")
    return restore_legacy_configuration(ControlPlaneStore.from_settings(settings), raw)


def _restore_sqlite_backup(settings: Settings, source: BinaryIO) -> None:
    destination = settings.data_file
    # A WAL next to the previous database must never be replayed against the restored copy.
    for path in (destination, Path(f"{destination}-wal"), Path(f"{destination}-shm"), Path(f"{destination}-journal")):
        if path.is_symlink() or (path != destination and path.exists()):
            raise ValueError("target database must be stopped with no journal files or symbolic links")

    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".restore-", dir=destination.parent) as directory:
        candidate = Path(directory) / BACKUP_DATA_FILE_NAME
        candidate.touch(mode=0o600)
        with candidate.open("wb") as output:
            output.write(_SQLITE_HEADER)
            shutil.copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
        try:
            restored = ControlPlaneStore.from_settings(settings, path=candidate)
            restored.verify_ready()
            restored.verify_backup()
        except (InvalidToken, ValueError, sqlite3.Error) as exc:
            raise ValueError("could not verify the backup with the configured storage key") from exc
        os.replace(candidate, destination)
        fsync_directory(destination.parent)
