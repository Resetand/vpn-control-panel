from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from vpn_control_plane.data import ControlPlaneStore, ExternalSubscriptionRecord
from vpn_control_plane.data.migrate import MigrationError, migrate_data
from vpn_control_plane.external_subscriptions.cache import ResolvedInboundsStore


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def _metadata(revision: int) -> dict[str, Any]:
    return {"id": revision, "created_at": "2026-11-25T12:00:00+00:00", "actor": "Owner", "description": "Updated"}


def test_migration_keeps_verified_legacy_feed_entries_available_offline(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    feeds = [
        {"name": name, "url": url, "updateInterval": 60}
        for name, url in [
            ("current", "https://a.test/feed"),
            ("changed", "https://b.test/feed"),
            ("template", "${{ env.TEST_FEED_URL }}"),
        ]
    ]
    _write_json(source, {"externalSubscriptions": feeds})
    os.utime(source, (1000, 1000))
    cache = tmp_path / "external_subscriptions.resolved.json"
    entry = {"slug": "server", "label": "Server", "uri": "ss://fixture", "updatedAt": "1970-01-01T00:20:00+00:00"}
    _write_json(
        cache,
        {
            "current": [entry],
            "template": [entry],
            "deleted": [entry],
            "changed": [{**entry, "updatedAt": "1970-01-01T00:10:00+00:00"}],
        },
    )
    os.utime(cache, (1300, 1300))
    target = tmp_path / "data"
    migrate_data(source, target)
    sources = [ExternalSubscriptionRecord.model_validate(s) for s in feeds]
    stored = ResolvedInboundsStore(target / cache.name)
    assert list(stored.load(sources)) == ["current"]
    assert stored.load(sources)["current"][0].uri == "ss://fixture"
    assert stored.load([sources[0].model_copy(update={"url": "https://other.test"})]) == {}
    assert "version" not in json.loads(cache.read_bytes())


def _legacy_revision(path: Path, revision: int, raw: dict[str, Any]) -> None:
    _write_json(path, {**_metadata(revision), "raw": raw})


def _migration_command(source: Path, destination: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "vpn_control_plane.data.migrate",
        "--source",
        str(source),
        "--destination",
        str(destination),
    ]


def test_migrates_legacy_history_without_resolving_environment_templates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    destination = tmp_path / "data"
    monkeypatch.delenv("VN_TEST_SECRET_NOT_SET", raising=False)
    raw = {"subscription": {"announce": "${{ env.VN_TEST_SECRET_NOT_SET }}"}, "nodes": []}
    _legacy_revision(history / "1.json", 1, {})
    _legacy_revision(history / "2.json", 2, raw)
    source.write_text(json.dumps(raw, indent=4, sort_keys=True), encoding="utf-8")
    old_data = source.read_bytes()
    old_revision = (history / "2.json").read_bytes()
    application: dict[str, Any] = {"status": "complete", "results": []}
    _write_json(history / "apply-2", application)
    (history / "index.sqlite3").write_bytes(b"derived data")

    result = subprocess.run(_migration_command(source, destination), capture_output=True, text=True, timeout=10)

    assert result.returncode == 0, result.stderr
    assert "revision: 2" in result.stdout
    assert (destination / "latest.json").readlink() == Path("2.json")
    assert json.loads((destination / "1.json").read_bytes()) == {}
    assert json.loads((destination / "2.json").read_bytes()) == raw
    assert json.loads((destination / ".history" / "2.json").read_bytes()) == _metadata(2)
    assert not (destination / ".history" / "index.sqlite3").exists()
    store = ControlPlaneStore(destination / "latest.json")
    assert store.snapshot().raw == raw
    assert store.read_application(2) == application
    assert [revision.id for revision in store.list_revisions()] == [2, 1]
    assert source.read_bytes() == old_data
    assert (history / "2.json").read_bytes() == old_revision


@pytest.mark.parametrize("pending_is_current", [True, False])
def test_only_recovers_pending_revision_when_legacy_configuration_matches(
    tmp_path: Path, pending_is_current: bool
) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    destination = tmp_path / "data"
    _legacy_revision(history / "1.json", 1, {})
    _legacy_revision(history / "pending", 2, {"subscription": {"announce": "Published"}})
    pending = (history / "pending").read_bytes()
    raw = {"subscription": {"announce": "Published" if pending_is_current else "Edited by hand"}}
    _write_json(source, raw)

    assert migrate_data(source, destination) == 2

    store = ControlPlaneStore(destination / "latest.json")
    current = store.snapshot()
    assert current.raw == raw
    assert current.revision.actor == ("Owner" if pending_is_current else "Внешнее изменение")
    assert (history / "pending").read_bytes() == pending


def test_repeated_migration_keeps_live_head(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    _write_json(source, {})
    destination = tmp_path / "data"
    assert migrate_data(source, destination) == 1
    store = ControlPlaneStore(destination / "latest.json")
    raw = {"subscription": {"announce": "Changed after migration"}}
    current = store.commit(raw, expected_revision=1, actor="Owner", description="Changed")

    assert migrate_data(source, destination) == 2
    assert (destination / "latest.json").readlink() == Path("2.json")
    assert store.snapshot().revision == current
    assert store.snapshot().raw == raw


def test_resumes_partial_import_without_replacing_matching_snapshot(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    destination = tmp_path / "data"
    destination.mkdir()
    raw = {"nodes": [], "subscription": {}}
    _write_json(source, raw)
    _legacy_revision(history / "1.json", 1, raw)
    staged_snapshot = destination / "1.json"
    staged_snapshot.write_text(json.dumps(raw, sort_keys=True), encoding="utf-8")
    staged_inode = staged_snapshot.stat().st_ino

    assert migrate_data(source, destination) == 1

    assert (destination / "latest.json").readlink() == Path("1.json")
    assert staged_snapshot.stat().st_ino == staged_inode
    assert json.loads((destination / ".history" / "1.json").read_bytes()) == _metadata(1)


@pytest.mark.parametrize("active", [True, False])
def test_refuses_to_replace_foreign_revision(tmp_path: Path, active: bool) -> None:
    source = tmp_path / "data.json"
    _write_json(source, {})
    destination = tmp_path / "data"
    destination.mkdir()
    foreign = destination / "1.json"
    raw = {"subscription": {"announce": "Other installation"}}
    _write_json(foreign, raw)
    current = destination / "latest.json"
    if active:
        current.symlink_to("1.json")

    with pytest.raises(MigrationError, match="conflicts with the configuration history"):
        migrate_data(source, destination)

    assert json.loads(foreign.read_bytes()) == raw
    assert current.is_symlink() == active


def test_never_activates_an_incomplete_legacy_history(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    _write_json(source, {})
    history = tmp_path / ".data.json.history"
    history.mkdir()
    _legacy_revision(history / "2.json", 2, {})
    destination = tmp_path / "data"

    with pytest.raises(MigrationError, match="missing revision 1"):
        migrate_data(source, destination)

    assert not (destination / "latest.json").is_symlink()


def test_copies_session_database_including_wal_and_external_subscription_cache(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    _write_json(source, {})
    original_db = tmp_path / "admin-sessions.sqlite3"
    cache = {"version": 1, "sources": {}}
    _write_json(tmp_path / "external_subscriptions.resolved.json", cache)
    destination = tmp_path / "data"

    with closing(sqlite3.connect(original_db)) as database:
        database.execute("PRAGMA journal_mode=WAL")
        database.execute("PRAGMA wal_autocheckpoint=0")
        database.execute("CREATE TABLE admin_session (token_digest TEXT PRIMARY KEY)")
        database.execute("INSERT INTO admin_session VALUES ('sample-digest')")
        database.commit()

        assert migrate_data(source, destination) == 1

        new_db = destination / original_db.name
        assert not (destination / "admin-sessions.sqlite3-wal").exists()
        assert new_db.stat().st_mode & 0o777 == 0o600
        with closing(sqlite3.connect(new_db)) as restored:
            assert restored.execute("SELECT token_digest FROM admin_session").fetchall() == [("sample-digest",)]
    assert json.loads((destination / "external_subscriptions.resolved.json").read_bytes()) == cache


def test_existing_session_database_conflict_does_not_publish_head(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    _write_json(source, {})
    destination = tmp_path / "data"
    destination.mkdir()
    for directory, digest in ((tmp_path, "old-session"), (destination, "new-session")):
        with closing(sqlite3.connect(directory / "admin-sessions.sqlite3")) as database, database:
            database.execute("CREATE TABLE admin_session (token_digest TEXT PRIMARY KEY)")
            database.execute("INSERT INTO admin_session VALUES (?)", (digest,))

    with pytest.raises(MigrationError, match="conflicts with the database"):
        migrate_data(source, destination)

    assert not (destination / "latest.json").is_symlink()
    with closing(sqlite3.connect(destination / "admin-sessions.sqlite3")) as database:
        assert database.execute("SELECT token_digest FROM admin_session").fetchall() == [("new-session",)]


def test_reuses_sessions_after_an_interrupted_import(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    _write_json(source, {})
    with closing(sqlite3.connect(tmp_path / "admin-sessions.sqlite3")) as database, database:
        database.execute("CREATE TABLE admin_session (token_digest TEXT PRIMARY KEY)")
        database.execute("INSERT INTO admin_session VALUES ('sample-digest')")
    cache_name = "external_subscriptions.resolved.json"
    _write_json(tmp_path / cache_name, {"version": 1, "sources": {}})
    destination = tmp_path / "data"
    destination.mkdir()
    conflicting_cache = destination / cache_name
    _write_json(conflicting_cache, {"version": 1, "sources": {"other": {}}})

    with pytest.raises(MigrationError, match="conflicts with the file being migrated"):
        migrate_data(source, destination)

    database_file = destination / "admin-sessions.sqlite3"
    database_inode = database_file.stat().st_ino
    assert not (destination / "latest.json").is_symlink()
    conflicting_cache.unlink()

    assert migrate_data(source, destination) == 1
    assert database_file.stat().st_ino == database_inode


def test_cli_uses_configured_external_cache_filename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "data.json"
    _write_json(source, {})
    relative = Path("cache") / "local-resolved.json"
    (tmp_path / relative.parent).mkdir()
    content: dict[str, Any] = {"version": 1, "sources": {}}
    _write_json(tmp_path / relative, content)
    destination = tmp_path / "data"
    monkeypatch.setenv("VPN_EXTERNAL_SUBSCRIPTIONS_RESOLVED", str(relative))

    result = subprocess.run(_migration_command(source, destination), capture_output=True, text=True, timeout=10)

    assert result.returncode == 0, result.stderr
    assert json.loads((destination / relative).read_bytes()) == content


def test_concurrent_migrations_publish_one_head(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    _write_json(source, {})
    destination = tmp_path / "data"
    command = _migration_command(source, destination)

    with (
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as first,
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as second,
    ):
        for process in (first, second):
            stdout, stderr = process.communicate(timeout=10)
            assert process.returncode == 0, stderr
            assert "revision: 1" in stdout

    assert (destination / "latest.json").readlink() == Path("1.json")
    assert sorted(path.name for path in destination.glob("*.json")) == ["1.json", "latest.json"]
