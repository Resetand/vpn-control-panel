from __future__ import annotations

import json
import tarfile
from io import BytesIO
from pathlib import Path

from vpn_control_plane.data import ConfigurationRevision, ControlPlaneStore

DATA_BACKUP_FILE_NAME = "vpn-control-plane-data.tar.gz"
BACKUP_DATA_FILE_NAME = "data.json"


def build_data_backup(data_file: Path) -> bytes:
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        if data_file.is_file():
            # Read through latest.json so the archive contains a standalone data.json.
            content = data_file.read_bytes()
            member = tarfile.TarInfo(BACKUP_DATA_FILE_NAME)
            member.mode = 0o600
            member.size = len(content)
            archive.addfile(member, BytesIO(content))
    return buffer.getvalue()


def write_data_backup(data_file: Path, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(build_data_backup(data_file))
    return output_path


def restore_data_backup(store: ControlPlaneStore, backup: bytes, *, raw_json: bool = False) -> ConfigurationRevision:
    if not raw_json:
        with tarfile.open(fileobj=BytesIO(backup), mode="r:gz") as archive:
            member = archive.getmember(BACKUP_DATA_FILE_NAME)
            if not member.isfile():
                raise ValueError("data.json in the archive must be a regular file")
            source = archive.extractfile(member)
            assert source is not None
            with source:
                backup = source.read()

    raw = json.loads(backup)
    if not isinstance(raw, dict):
        raise ValueError("expected a JSON object")
    return store.restore(raw)
