import base64
import gzip
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from vpn_control_plane.data.store import ControlPlaneStore
from vpn_control_plane.db.migrations import status

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def legacy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VPN_STORAGE_KEY", base64.urlsafe_b64encode(bytes(32)).decode())
    path = tmp_path / "control-plane.db"
    path.write_bytes(gzip.decompress((ROOT / "tests/fixtures/sqlite-v2.db.gz").read_bytes()))
    return path


def test_status_and_backup_leave_a_pending_migration_untouched(legacy: Path) -> None:
    before = legacy.read_bytes()
    assert status(legacy, "control-plane").pending == ("003-limit-encryption-to-panel-and-bot-tokens",)
    missing = legacy.with_name("missing.sqlite3")
    assert status(missing, "admin-sessions").missing
    assert not missing.exists()

    store = ControlPlaneStore(legacy)
    with pytest.raises(ValueError, match="requires migration"):
        store.set_service_credentials(backup_token=None, telegram_token=None)
    copy = legacy.with_name("backup.db")
    store.online_backup(copy)

    assert legacy.read_bytes() == before
    assert status(copy, "control-plane") == status(legacy, "control-plane")


def test_interrupted_install_is_retryable_and_current_database_is_not_replaced(legacy: Path) -> None:
    before = legacy.read_bytes()
    program = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from vpn_control_plane.data.store import ControlPlaneStore
with patch.object(os, 'replace', side_effect=lambda *args: os._exit(82)):
    ControlPlaneStore(Path(sys.argv[1])).migrate_schema()
"""
    result = subprocess.run([sys.executable, "-c", program, str(legacy)], capture_output=True, timeout=20)
    assert result.returncode == 82, result.stderr
    assert legacy.read_bytes() == before
    store = ControlPlaneStore(legacy)
    store.migrate_schema()
    store.verify_backup()
    after = legacy.stat()
    store.migrate_schema()
    assert legacy.stat().st_ino == after.st_ino
    assert legacy.stat().st_mtime_ns == after.st_mtime_ns
    assert status(legacy, "control-plane").current


def test_new_sql_migration_applies_through_the_cli_and_older_build_refuses_it(legacy: Path, tmp_path: Path) -> None:
    # Give the next release its own package, just as two independently built images would have.
    package = tmp_path / "src/vpn_control_plane"
    shutil.copytree(ROOT / "src/vpn_control_plane", package, ignore=shutil.ignore_patterns("__pycache__"))
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "src"), "VPN_DATA_FILE": str(legacy)}
    subprocess.run(
        [sys.executable, "-m", "vpn_control_plane.db.changelog", "control-plane", "add-client-comment-index"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
    )
    step = package / "db/changelog/control-plane/004-add-client-comment-index.sql"
    with step.open("a") as stream:
        stream.write("CREATE INDEX client_by_comment ON client(comment);\n")
    subprocess.run(
        [sys.executable, "-m", "vpn_control_plane.db", "migrate"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
    )
    with closing(sqlite3.connect(legacy)) as db:
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='client_by_comment'").fetchone() == (1,)
    with pytest.raises(ValueError, match="unknown migrations"):
        ControlPlaneStore(legacy).migrate_schema()
