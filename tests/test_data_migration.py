import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest

from vpn_control_plane.data import ControlPlaneStore, ExternalSubscriptionRecord
from vpn_control_plane.data.migrate import MigrationError, migrate_data, restore_legacy_configuration
from vpn_control_plane.data.tokens import public_subscription_token
from vpn_control_plane.external_subscriptions.cache import ResolvedInboundsStore, source_definition

KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def revision_metadata(revision: int) -> dict[str, object]:
    return {"id": revision, "created_at": "2026-10-20T15:00:00+00:00", "actor": "Owner", "description": "First"}


def test_numbered_history_preserves_metadata_application_and_legacy_defaults(tmp_path: Path) -> None:
    source = tmp_path / "numbered"
    history = source / ".history"
    history.mkdir(parents=True)
    raw = {
        "nodes": [
            {"id": 1, "host": "node.example", "port": 443, "apiToken": "${{ env.TEST_NODE_TOKEN }}", "monitoring": {}}
        ],
        "clients": [{"id": "123", "abroadInboundTags": []}],
        "subscription": {"profileTitle": "${{ env.TEST_PROFILE_TITLE }}"},
    }
    write_json(source / "1.json", raw)
    write_json(history / "1.json", revision_metadata(1))
    write_json(history / "apply-1", {"status": "partial", "results": []})
    (source / "latest.json").symlink_to("1.json")
    destination = tmp_path / "state.db"

    report = migrate_data(
        source,
        destination,
        key=KEY,
        environment={"TEST_NODE_TOKEN": "synthetic-secret-node", "TEST_PROFILE_TITLE": "Historical"},
    )

    assert report.revision == 1
    store = ControlPlaneStore(destination, key=KEY)
    [revision] = store.list_revisions()
    assert (revision.actor, revision.description) == ("Owner", "First")
    assert store.read_application(revision.id) == {"status": "partial", "results": []}
    state = store.load_state()
    [client] = state.clients
    assert client.sub_id is None
    assert client.effective_sub_id == "123"
    assert client.telegram_id == "123"
    assert client.subscription_inbounds == {"abroad": []}
    assert state.subscription_types["abroad"].profile_title == "Historical (Abroad)"
    assert state.nodes[0].api_token == "synthetic-secret-node"
    assert b"synthetic-secret-node" not in destination.read_bytes()


def test_invalid_import_does_not_install_or_expose_a_token(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    secret = "synthetic-secret-client"
    write_json(source, {"clients": [{"id": "one", "subId": secret}, {"id": "two", "legacySubId": secret}]})
    destination = tmp_path / "state.db"

    with pytest.raises(MigrationError, match="revision 1") as caught:
        migrate_data(source, destination, key=KEY, environment={})

    assert secret not in str(caught.value)
    assert not destination.exists()


@pytest.mark.parametrize("numbered", [True, False])
def test_import_preserves_missing_owner_application_as_unverified(tmp_path: Path, numbered: bool) -> None:
    source = tmp_path / "latest.json" if numbered else tmp_path / "data.json"
    history = tmp_path / (".history" if numbered else ".data.json.history")
    history.mkdir()
    active = {"subscription": {"announce": "New notice"}}
    revisions = (("Telegram", {"subscription": {"announce": "Old notice"}}), ("Владелец", active))
    for revision, (actor, raw) in enumerate(revisions, 1):
        metadata = {**revision_metadata(revision), "actor": actor}
        if numbered:
            write_json(tmp_path / f"{revision}.json", raw)
            write_json(history / f"{revision}.json", metadata)
        else:
            write_json(history / f"{revision}.json", {**metadata, "raw": raw})
    if numbered:
        source.symlink_to("2.json")
    else:
        write_json(source, active)
    destination = tmp_path / "state.db"

    migrate_data(source, destination, key=KEY, environment={})

    store = ControlPlaneStore(destination, key=KEY)
    assert store.read_application(1) is None
    assert store.read_application(2) == {"status": "unverified", "results": []}


@pytest.mark.parametrize("client", [{"id": "manual", "telegramId": "123"}, {"id": "0123", "telegramId": "123"}])
def test_ambiguous_telegram_binding_does_not_grant_new_access(tmp_path: Path, client: dict[str, str]) -> None:
    source, destination = tmp_path / "data.json", tmp_path / "state.db"
    write_json(source, {"clients": [client]})

    with pytest.raises(MigrationError, match="client row 1: .*Telegram|client row 1: .*bot lookup"):
        migrate_data(source, destination, key=KEY, environment={})

    assert not destination.exists()


@pytest.mark.parametrize("panel_id", ["01234567", "0", "١٢٣"])
def test_legacy_history_preserves_panel_id_without_binding_an_unmatched_telegram_user(
    tmp_path: Path, panel_id: str
) -> None:
    source, destination = tmp_path / "data.json", tmp_path / "state.db"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    write_json(history / "1.json", {**revision_metadata(1), "raw": {"clients": [{"id": panel_id}]}})
    write_json(source, {})

    report = migrate_data(source, destination, key=KEY, environment={})

    assert report.revision == 2
    store = ControlPlaneStore(destination, key=KEY)
    historical = store.read_revision(1)
    assert historical is not None
    store.commit(historical.raw, expected_revision=2, actor="Owner", description="Restore", restored_from=1)
    subscription = store.subscription(panel_id, "default")
    assert subscription is not None
    _, client = subscription
    assert client.id == panel_id
    assert client.telegram_id is None


def test_dry_run_validates_without_installing_database(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    write_json(source, {})
    destination = tmp_path / "unused" / "state.db"

    report = migrate_data(source, destination, key=KEY, environment={}, dry_run=True)

    assert report.revision == 1
    assert not destination.parent.exists()


def test_retry_preserves_newer_live_revisions(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    write_json(source, {})
    destination = tmp_path / "state.db"
    migrate_data(source, destination, key=KEY, environment={})
    store = ControlPlaneStore(destination, key=KEY)
    current = restore_legacy_configuration(store, {"subscription": {"announce": "Later"}}, environment={})

    result = migrate_data(source, destination, key=KEY, environment={})

    assert result.revision == current.id
    assert store.snapshot().revision == current


def test_migration_preserves_public_token_salt_and_service_credentials(tmp_path: Path) -> None:
    source, database = tmp_path / "data.json", tmp_path / "state.db"
    write_json(source, {"clients": [{"id": "client", "subId": "primary-fixture", "legacySubId": "legacy-fixture"}]})
    environment = {
        "VPN_SUBSCRIPTION_TOKEN_SALT": "synthetic-secret-public-salt",
        "VPN_TELEGRAM_BOT_TOKEN": "synthetic-secret-telegram",
        "BACKUP_HTTP_TOKEN": "synthetic-secret-backup",
    }

    migrate_data(source, database, key=KEY, environment=environment)

    store = ControlPlaneStore(database, key=KEY)
    public = public_subscription_token("primary-fixture", environment["VPN_SUBSCRIPTION_TOKEN_SALT"])
    for token in ("primary-fixture", "legacy-fixture", public):
        selection = store.subscription(token, "default")
        assert selection is not None
        assert selection[1].id == "client"
    assert store.telegram_token() == environment["VPN_TELEGRAM_BOT_TOKEN"]
    assert store.authorize_backup(environment["BACKUP_HTTP_TOKEN"])
    encoded = database.read_bytes()
    assert all(secret.encode() not in encoded for secret in environment.values())


def test_import_keeps_fingerprinted_cache_available_offline(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    feed = {"name": "test", "url": "https://feed.example/synthetic-secret-url", "updateInterval": 60}
    write_json(source, {"externalSubscriptions": [feed]})
    projected_feed = ExternalSubscriptionRecord.model_validate(feed)
    cached_uri = "vless://synthetic-secret-cached"
    write_json(
        source.with_name("external_subscriptions.resolved.json"),
        {
            "version": 1,
            "sources": {
                "test": {
                    "fingerprint": sha256(source_definition(projected_feed).encode()).hexdigest(),
                    "entries": [
                        {"slug": "old", "label": "Older", "uri": cached_uri, "updatedAt": "2026-10-20T15:00:00+00:00"}
                    ],
                }
            },
        },
    )
    destination = tmp_path / "state.db"

    migrate_data(source, destination, key=KEY, environment={})

    [entry] = ResolvedInboundsStore(ControlPlaneStore(destination, key=KEY)).load([projected_feed])["test"]
    assert entry.uri == cached_uri
    assert b"synthetic-secret-cached" not in destination.read_bytes()


def test_feed_rename_in_history_preserves_cache_identity_across_restore(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    old = {"name": "before", "url": "https://feed.example/source", "updateInterval": 60}
    new = {**old, "name": "after"}
    write_json(history / "1.json", {**revision_metadata(1), "raw": {"externalSubscriptions": [old]}})
    write_json(source, {"externalSubscriptions": [new]})
    fingerprint = sha256(source_definition(ExternalSubscriptionRecord.model_validate(new)).encode()).hexdigest()
    entry = {"slug": "item", "label": "Item", "uri": "vless://fixture", "updatedAt": "2026-10-20T15:00:00+00:00"}
    write_json(
        source.with_name("external_subscriptions.resolved.json"),
        {"version": 1, "sources": {"after": {"fingerprint": fingerprint, "entries": [entry]}}},
    )
    database = tmp_path / "state.db"
    migrate_data(source, database, key=KEY, environment={})
    store = ControlPlaneStore(database, key=KEY)
    revision = store.read_revision(1)
    assert revision is not None

    store.commit(revision.raw, expected_revision=2, actor="Owner", description="Restore", restored_from=1)

    assert list(ResolvedInboundsStore(store).load(store.load_feeds())) == ["before"]


def test_migration_keeps_renamed_feed_identity_when_its_old_name_reappears(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    old = {"name": "before", "url": "https://feed.example/source", "updateInterval": 60}
    new = {**old, "name": "after"}
    for revision, feed in enumerate([old, new], start=1):
        write_json(
            history / f"{revision}.json",
            {**revision_metadata(revision), "raw": {"externalSubscriptions": [feed]}},
        )
    write_json(source, {"externalSubscriptions": [new, old]})
    database = tmp_path / "state.db"

    migrate_data(source, database, key=KEY, environment={})

    store = ControlPlaneStore(database, key=KEY)
    cache = ResolvedInboundsStore(store)
    ids = {feed.subscription.name: feed.id for feed in cache.sources()}
    assert ids["after"] != ids["before"]
    historical = store.read_revision(1)
    assert historical is not None
    store.commit(historical.raw, expected_revision=3, actor="Owner", description="Restore", restored_from=1)
    [restored] = cache.sources()
    assert (restored.subscription.name, restored.id) == ("before", ids["after"])


def test_identity_reused_after_deletion_is_reported_when_its_source_changed(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    old = {"name": "provider", "url": "https://feed.example/old", "updateInterval": 60}
    new = {**old, "url": "https://replacement.example/new"}
    write_json(history / "1.json", {**revision_metadata(1), "raw": {"externalSubscriptions": [old]}})
    write_json(history / "2.json", {**revision_metadata(2), "raw": {}})
    write_json(source, {"externalSubscriptions": [new]})
    database = tmp_path / "state.db"

    with pytest.raises(MigrationError, match="revision 3: .*reused"):
        migrate_data(source, database, key=KEY, environment={})

    assert not database.exists()


@pytest.mark.parametrize("pending_is_current", [True, False])
def test_pending_old_revision_only_keeps_metadata_when_it_was_published(
    tmp_path: Path, pending_is_current: bool
) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    write_json(history / "1.json", {**revision_metadata(1), "raw": {}})
    pending = history / "pending"
    write_json(pending, {**revision_metadata(2), "raw": {"subscription": {"announce": "Pending"}}})
    announcement = "Pending" if pending_is_current else "Edited by hand"
    write_json(source, {"subscription": {"announce": announcement}})
    original = pending.read_bytes()
    destination = tmp_path / "state.db"

    report = migrate_data(source, destination, key=KEY, environment={})

    assert report.revision == 2
    store = ControlPlaneStore(destination, key=KEY)
    assert store.snapshot().revision.actor == ("Owner" if pending_is_current else "Внешнее изменение")
    assert store.load_state().subscription_types["default"].announce == announcement
    assert pending.read_bytes() == original


def test_missing_history_revision_prevents_install(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    write_json(history / "2.json", {**revision_metadata(2), "raw": {}})
    write_json(source, {})
    destination = tmp_path / "state.db"

    with pytest.raises(MigrationError, match="missing revision 1"):
        migrate_data(source, destination, key=KEY, environment={})

    assert not destination.exists()


def test_unversioned_cache_import_needs_matching_literal_config_and_timestamps(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    feeds = [
        {"name": name, "url": url, "updateInterval": 60}
        for name, url in [
            ("current", "https://a.test/feed"),
            ("changed", "https://b.test/feed"),
            ("template", "${{ env.TEST_FEED_URL }}"),
        ]
    ]
    write_json(source, {"externalSubscriptions": feeds})
    os.utime(source, (1000, 1000))
    cache = tmp_path / "external_subscriptions.resolved.json"
    entry = {"slug": "server", "label": "Server", "uri": "ss://fixture", "updatedAt": "1970-01-01T00:20:00+00:00"}
    write_json(
        cache,
        {
            "current": [entry],
            "template": [entry],
            "deleted": [entry],
            "changed": [{**entry, "updatedAt": "1970-01-01T00:10:00+00:00"}],
        },
    )
    os.utime(cache, (1300, 1300))
    destination = tmp_path / "state.db"

    migrate_data(source, destination, key=KEY, environment={"TEST_FEED_URL": "https://c.test/feed"})

    store = ControlPlaneStore(destination, key=KEY)
    assert list(ResolvedInboundsStore(store).load(store.load_feeds())) == ["current"]
    assert "version" not in json.loads(cache.read_bytes())


def test_session_database_moves_with_uncheckpointed_writes(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    write_json(source, {})
    sessions = tmp_path / "admin-sessions.sqlite3"
    destination = tmp_path / "data" / "state.db"
    with closing(sqlite3.connect(sessions)) as original:
        original.execute("PRAGMA journal_mode=WAL")
        original.execute("PRAGMA wal_autocheckpoint=0")
        original.execute("CREATE TABLE admin_session (token_digest TEXT PRIMARY KEY)")
        original.execute("INSERT INTO admin_session VALUES ('fixture-digest')")
        original.commit()

        migrate_data(source, destination, key=KEY, environment={})

    with closing(sqlite3.connect(destination.with_name(sessions.name))) as restored:
        assert restored.execute("SELECT token_digest FROM admin_session").fetchall() == [("fixture-digest",)]


@pytest.mark.parametrize("dry_run", [True, False])
def test_distinct_session_database_prevents_install(tmp_path: Path, dry_run: bool) -> None:
    source = tmp_path / "data.json"
    write_json(source, {})
    dest = tmp_path / "other"
    dest.mkdir()
    for directory, table in [(tmp_path, "legacy"), (dest, "live")]:
        with closing(sqlite3.connect(directory / "admin-sessions.sqlite3")) as session:
            session.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")

    with pytest.raises(MigrationError, match="session database differs"):
        migrate_data(source, dest / "state.db", key=KEY, environment={}, dry_run=dry_run)

    assert not (dest / "state.db").exists()


def test_concurrent_cli_imports_install_one_complete_database(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    write_json(source, {})
    destination = tmp_path / "state.db"
    command = [
        sys.executable,
        "-m",
        "vpn_control_plane.data.migrate",
        "--source",
        str(source),
        "--destination",
        str(destination),
        "--env-file",
        str(tmp_path / "none.env"),
    ]
    environment = {**os.environ, "VPN_STORAGE_KEY": KEY}
    with (
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment) as first,
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment) as second,
    ):
        outcomes = []
        for process in (first, second):
            output, error = process.communicate(timeout=10)
            assert process.returncode == 0, error
            outcomes.append(output.split(".", maxsplit=1)[0])
    assert sorted(outcomes) == ["Database already installed", "Imported"]
    assert ControlPlaneStore(destination, key=KEY).snapshot().revision.id == 1
