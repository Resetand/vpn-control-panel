import base64
import gzip
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import pytest

from storage import client_id, node_id, profile_id
from vpn_control_plane.data import ControlPlaneStore, ExternalSubscriptionRecord
from vpn_control_plane.data.legacy_identity import legacy_entity_id
from vpn_control_plane.data.migrate import MigrationError, migrate_data, restore_legacy_configuration
from vpn_control_plane.data.tokens import public_subscription_token
from vpn_control_plane.external_subscriptions.cache import (
    ResolvedExternalInbound,
    ResolvedInboundsStore,
    source_definition,
)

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
    assert client.subscription_inbounds == {profile_id("abroad"): []}
    assert state.subscription_types[profile_id("abroad")].profile_title == "Historical (Abroad)"
    assert state.nodes[0].id == node_id(1)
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
    assert client.id == client_id(panel_id)
    assert client.xui_email == panel_id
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
        assert selection[1].id == client_id("client")
        assert selection[1].xui_email == "client"
    assert store.telegram_token() == environment["VPN_TELEGRAM_BOT_TOKEN"]
    assert store.authorize_backup(environment["BACKUP_HTTP_TOKEN"])
    encoded = database.read_bytes()
    assert environment["VPN_SUBSCRIPTION_TOKEN_SALT"].encode() in encoded
    assert environment["VPN_TELEGRAM_BOT_TOKEN"].encode() not in encoded
    assert environment["BACKUP_HTTP_TOKEN"].encode() not in encoded


def test_import_keeps_fingerprinted_cache_available_offline(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    feed = {"name": "test", "url": "https://feed.example/synthetic-secret-url", "updateInterval": 60}
    write_json(source, {"externalSubscriptions": [feed]})
    feed_id = legacy_entity_id("subscription_feed", "test")
    projected_feed = ExternalSubscriptionRecord.model_validate({**feed, "id": feed_id})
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

    [entry] = ResolvedInboundsStore(ControlPlaneStore(destination, key=KEY)).load([projected_feed])[feed_id]
    assert entry.uri == cached_uri
    assert cached_uri.encode() in destination.read_bytes()


def test_feed_rename_in_history_preserves_cache_identity_across_restore(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    old = {"name": "before", "url": "https://feed.example/source", "updateInterval": 60}
    new = {**old, "name": "after"}
    write_json(history / "1.json", {**revision_metadata(1), "raw": {"externalSubscriptions": [old]}})
    write_json(source, {"externalSubscriptions": [new]})
    feed_id = legacy_entity_id("subscription_feed", "before")
    projected_feed = ExternalSubscriptionRecord.model_validate({**new, "id": feed_id})
    fingerprint = sha256(source_definition(projected_feed).encode()).hexdigest()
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

    assert store.load_feeds()[0].name == "before"
    assert list(ResolvedInboundsStore(store).load(store.load_feeds())) == [feed_id]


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


def test_identity_recreated_after_deletion_starts_new_history(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    old = {"name": "provider", "url": "https://feed.example/old", "updateInterval": 60}
    new = {**old, "url": "https://replacement.example/new"}
    write_json(history / "1.json", {**revision_metadata(1), "raw": {"externalSubscriptions": [old]}})
    write_json(history / "2.json", {**revision_metadata(2), "raw": {}})
    write_json(source, {"externalSubscriptions": [new]})
    database = tmp_path / "state.db"

    migrate_data(source, database, key=KEY, environment={})

    store = ControlPlaneStore(database, key=KEY)
    original = store.read_revision(1)
    assert original is not None
    [recreated] = store.load_feeds()
    assert recreated.id != original.raw["externalSubscriptions"][0]["id"]
    assert [revision.id for revision in store.list_revisions(record=("provider", recreated.id))] == [3]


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
    assert store.load_state().subscription_types[profile_id("default")].announce == announcement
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
    expected_feed_id = legacy_entity_id("subscription_feed", "current")
    assert list(ResolvedInboundsStore(store).load(store.load_feeds())) == [expected_feed_id]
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


@pytest.fixture(params=[1, 2])
def old_sqlite_backup(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    # These backups were created by the original store and migrate_data at 5fff64b (v1) and ba0a3d3 (v2).
    fixture = Path(__file__).parent / "fixtures" / f"sqlite-v{request.param}.db.gz"
    database = tmp_path / "state.db"
    database.write_bytes(gzip.decompress(fixture.read_bytes()))
    return database


def test_existing_sqlite_backup_upgrade_preserves_configuration_and_history(old_sqlite_backup: Path) -> None:
    with closing(sqlite3.connect(old_sqlite_backup)) as db:
        node, ciphertext = db.execute("SELECT id, api_token_ciphertext FROM node").fetchone()
        implicit_client = db.execute("SELECT id FROM client WHERE xui_email='123'").fetchone()[0]
        feed, static, panel = [
            db.execute("SELECT id FROM inbound WHERE label=?", (label,)).fetchone()[0]
            for label in ("Feed", "Static", "Panel")
        ]
    store = ControlPlaneStore(old_sqlite_backup, key=KEY)

    store.migrate_schema()
    store.verify_backup()

    with store.connection() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("SELECT api_token_ciphertext FROM node").fetchone()[0] == ciphertext
    assert [revision.id for revision in store.list_revisions()] == [3, 2, 1]
    assert store.snapshot().revision.restored_from == 2
    assert [revision.id for revision in store.list_revisions(record=("client", implicit_client))] == [3, 2, 1]
    assert store.read_application(1) == {
        "status": "partial",
        "results": [{"message": "fixture-1"}, {"message": "fixture-2"}],
    }
    assert store.token_salt == "fixture-public-salt"
    assert store.telegram_token() == "fixture-telegram"
    assert store.authorize_backup("fixture-backup")

    state = store.load_state()
    [loaded_node] = state.nodes
    assert (loaded_node.id, loaded_node.base_path, loaded_node.api_token) == (
        node,
        "/panel-fixture/",
        "fixture-node-credential",
    )
    assert state.clients[0].comment == "Последний"
    assert next(inbound for inbound in state.external_inbounds if inbound.id == static).uri == "vless://fixture-static"
    profile = next(profile for profile in state.subscription_types.values() if profile.code == "default")
    assert profile.inbound_ids == [panel, static, feed]
    assert profile.profile_web_page_url == "https://page.test/пример"
    assert profile.subscription_userinfo == "upload=100; download=200"
    assert profile.support_url == "https://support.test/fixtures"
    assert profile.routing == "fixture-routing"
    assert profile.routing_enable is True

    for current, legacy, email in (
        ("123", "123", "123"),
        ("legacy@example.test", "separate-legacy", "legacy@example.test"),
        ("explicit-current", "explicit-legacy", "explicit"),
    ):
        for token in (current, legacy, public_subscription_token(current, store.token_salt)):
            selected = store.subscription(token, "default")
            assert selected is not None
            assert selected[1].xui_email == email
            assert selected[1].sub_id == (None if email == "123" else current)
            assert selected[1].legacy_sub_id == legacy


def test_existing_sqlite_backup_upgrade_preserves_cache_for_restored_feed(old_sqlite_backup: Path) -> None:
    store = ControlPlaneStore(old_sqlite_backup, key=KEY)
    store.migrate_schema()
    cache = ResolvedInboundsStore(store)
    assert [feed.subscription.name for feed in cache.sources()] == ["live"]

    historical = store.read_revision(1)
    assert historical is not None
    store.commit(historical.raw, expected_revision=3, actor="Owner", description="Restore", restored_from=1)

    sources = cache.sources()
    assert [source.subscription.name for source in sources] == ["live", "removed"]
    instant = datetime(2026, 10, 20, tzinfo=UTC)
    assert [source.refreshed_at for source in sources] == [instant, instant]
    assert cache.load(store.load_feeds()) == {
        source.id: [
            ResolvedExternalInbound(
                slug="edge",
                label="Edge",
                uri=f"vless://fixture-{source.subscription.name}",
                updatedAt=instant.isoformat(),
            )
        ]
        for source in sources
    }
    assert store.load_state().clients[0].comment == "Первый"


@pytest.mark.parametrize(
    "failure", ["wrong-key", "outer-ciphertext", "node-ciphertext", "invalid-row", "head-mismatch"]
)
def test_old_sqlite_backup_upgrade_rolls_back_on_invalid_data(old_sqlite_backup: Path, failure: str) -> None:
    key, error = KEY, "invalid configuration snapshot 2"
    if failure == "wrong-key":
        key = base64.urlsafe_b64encode(bytes([1]) * 32).decode("ascii")
        error = "storage key does not match the database"
    with closing(sqlite3.connect(old_sqlite_backup)) as db:
        if failure == "outer-ciphertext":
            db.execute("UPDATE config_revision SET snapshot_ciphertext=? WHERE id=2", (b"broken",))
        elif failure in ("node-ciphertext", "invalid-row"):
            cipher = ControlPlaneStore(old_sqlite_backup, key=KEY).cipher
            original = db.execute("SELECT snapshot_ciphertext FROM config_revision WHERE id=2").fetchone()[0]
            snapshot = json.loads(cipher.decrypt(original))
            if failure == "node-ciphertext":
                snapshot["node"][0]["api_token_ciphertext"] = base64.b64encode(b"broken").decode("ascii")
            else:
                snapshot["node"][0] = "broken"
            db.execute(
                "UPDATE config_revision SET snapshot_ciphertext=? WHERE id=2", (cipher.encrypt(json.dumps(snapshot)),)
            )
        elif failure == "head-mismatch":
            db.execute("UPDATE client SET comment='out of band' WHERE xui_email='123'")
            error = "configuration differs from the published revision"
        db.commit()
        contents = list(db.iterdump())
        version = db.execute("PRAGMA user_version").fetchone()[0]

    with pytest.raises(ValueError, match=error):
        ControlPlaneStore(old_sqlite_backup, key=key).migrate_schema()

    with closing(sqlite3.connect(old_sqlite_backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert list(db.iterdump()) == contents


def test_standalone_json_restore_keeps_imported_entities_added_after_revision_one(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    history = tmp_path / ".data.json.history"
    history.mkdir()
    write_json(history / "1.json", {**revision_metadata(1), "raw": {}})
    raw = {
        "nodes": [
            {
                "id": 123,
                "host": "node.test",
                "port": 443,
                "apiToken": "fixture-credential",
                "inbounds": [{"tag": "panel", "label": "Panel", "xuiInboundId": 1}],
            }
        ],
        "clients": [{"id": "101", "subId": "fixture-token", "subscriptionInbounds": {"personal": ["edge", "panel"]}}],
        "externalSubscriptions": [{"name": "provider", "url": "https://feed.test", "updateInterval": 60}],
        "externalInbounds": [{"tag": "edge", "label": "Feed entry", "uri": "@provider:edge"}],
        "subscriptionTypes": {
            "default": {"label": "Default", "inboundTags": ["panel"]},
            "abroad": {"label": "Abroad", "inboundTags": []},
            "personal": {"label": "Personal", "inboundTags": ["edge"]},
        },
    }
    write_json(source, raw)
    database = tmp_path / "state.db"
    migrate_data(source, database, key=KEY, environment={})
    store = ControlPlaneStore(database, key=KEY)
    original = store.snapshot()
    cache = ResolvedInboundsStore(store)
    [feed] = cache.sources()
    instant = datetime(2026, 10, 20, tzinfo=UTC)
    entry = ResolvedExternalInbound(slug="edge", label="Edge", uri="vless://fixture", updatedAt=instant.isoformat())
    assert cache.save(feed, [entry], refreshed_at=instant)

    assert restore_legacy_configuration(store, raw, environment={}) == original.revision

    moved = store.load_state()
    moved.nodes[0].host = "another.test"
    moved.nodes[0].inbounds[0].label = "Renamed panel inbound"
    moved.external_inbounds[0].label = "Renamed external inbound"
    moved.external_subscriptions[0].name = "renamed-provider"
    moved.clients[0].xui_email = "renamed-email"
    personal_id = moved.subscription_id("personal")
    assert personal_id is not None
    moved.subscription_types[personal_id].code = "renamed-profile"
    store.commit(
        moved.model_dump(by_alias=True), expected_revision=original.revision.id, actor="Owner", description="Rename"
    )

    restored = restore_legacy_configuration(store, raw, environment={})

    assert store.snapshot().raw == original.raw
    assert restored.id == 4
    assert restore_legacy_configuration(store, raw, environment={}) == restored
    assert cache.load(store.load_feeds()) == {feed.id: [entry]}
    assert [revision.id for revision in store.list_revisions(record=("client", moved.clients[0].id))] == [4, 3, 2]


def test_standalone_json_restore_rejects_multiple_possible_nodes(tmp_path: Path) -> None:
    source = tmp_path / "data.json"
    database = tmp_path / "state.db"
    node = {"host": "panel.test", "port": 443, "apiToken": "fixture-credential"}
    write_json(source, {"nodes": [{**node, "id": 1}, {**node, "id": 2}]})
    migrate_data(source, database, key=KEY, environment={})
    store = ControlPlaneStore(database, key=KEY)
    original = store.snapshot()

    with pytest.raises(MigrationError, match="ambiguous node identity"):
        restore_legacy_configuration(store, {"nodes": [{**node, "id": 3}]}, environment={})

    assert store.snapshot() == original
