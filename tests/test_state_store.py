from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from storage import client_id, inbound_id, profile_id, seed_configuration, seed_store
from vpn_control_plane.data import (
    ClientRecord,
    ControlPlaneStore,
    RevisionConflictError,
    StateValidationError,
    effective_inbound_ids,
    provisioned_inbound_ids,
    subscription_metadata,
)
from vpn_control_plane.data.configuration import RawConfiguration
from vpn_control_plane.data.legacy import MigrationError, normalize_legacy_configuration

LEGACY_ENV = {"EU_API_TOKEN": "eu-token"}


def legacy_configuration() -> RawConfiguration:
    return {
        "nodes": [
            {
                "id": 1,
                "host": "eu.example.test",
                "port": 2053,
                "basePath": "panel",
                "apiToken": "${{ env.EU_API_TOKEN }}",
                "xuiFallbackClientEmail": "node-fallback@example.test",
                "inbounds": [
                    {
                        "tag": "eu",
                        "label": "EU",
                        "xuiInboundId": 1,
                        "xuiFallbackClientEmail": "inbound-fallback@example.test",
                    }
                ],
            }
        ],
        "externalInbounds": [{"tag": "extra", "label": "Extra", "uri": "vless://example#Extra"}],
        "clients": [
            {
                "id": "123456789",
                "comment": "Client",
                "subId": "personal-token",
                "legacySubId": "123456789",
            }
        ],
        "defaultClientInboundTags": ["eu", "extra"],
        "subscription": {"profileTitle": "base64:VGVzdA==", "happProviderId": "GP7N53Lz", "routingEnable": True},
    }


def test_store_reads_normalized_legacy_configuration(tmp_path: Path) -> None:
    raw = normalize_legacy_configuration(legacy_configuration(), LEGACY_ENV)
    store = seed_configuration(tmp_path / "state.db", raw)

    state = store.load_state()

    assert state.nodes[0].base_path == "/panel/"
    assert state.nodes[0].api_token == "eu-token"
    assert state.nodes[0].xui_fallback_client_email == "node-fallback@example.test"
    assert state.nodes[0].inbounds[0].xui_fallback_client_email == "inbound-fallback@example.test"
    assert state.external_inbounds[0].id == inbound_id("extra")
    assert state.clients[0].id == client_id("123456789")
    assert state.clients[0].xui_email == "123456789"
    assert state.clients[0].telegram_id == "123456789"
    assert state.clients[0].effective_sub_id == "personal-token"
    assert state.clients[0].legacy_subscription_ids == {"123456789"}
    assert effective_inbound_ids(state, state.clients[0], profile_id("default")) == [
        inbound_id("eu"),
        inbound_id("extra"),
    ]
    assert state.subscription_types[profile_id("default")].profile_title == "base64:VGVzdA=="
    assert (
        state.subscription_types[profile_id("default")].happ_provider_id
        == state.subscription_types[profile_id("abroad")].happ_provider_id
    )
    assert state.subscription_types[profile_id("default")].routing_enable is True


@pytest.mark.parametrize(
    ("global_abroad", "client_fields", "expected"),
    [
        (None, {}, ["eu", "extra"]),
        (None, {"inboundTags": ["extra"]}, ["eu", "extra"]),
        (["extra"], {}, ["extra"]),
        (["extra"], {"inboundTags": ["eu"]}, ["extra"]),
        (["extra"], {"abroadInboundTags": ["eu"]}, ["eu"]),
        (None, {"inboundTags": ["extra"], "abroadInboundTags": []}, []),
    ],
)
def test_imported_abroad_defaults_preserve_absent_and_empty_lists(
    tmp_path: Path, global_abroad: list[str] | None, client_fields: dict[str, object], expected: list[str]
) -> None:
    raw = legacy_configuration()
    raw["clients"] = [{"id": "123", **client_fields}]
    if global_abroad is not None:
        raw["defaultClientAbroadInboundTags"] = global_abroad
    store = seed_configuration(tmp_path / "state.db", normalize_legacy_configuration(raw, LEGACY_ENV))

    state = store.load_state()

    assert effective_inbound_ids(state, state.clients[0], profile_id("abroad")) == [inbound_id(tag) for tag in expected]


def test_provisioned_inbounds_cover_default_and_abroad_sets(tmp_path: Path) -> None:
    raw = legacy_configuration()
    raw["clients"] = [{"id": "123", "inboundTags": ["extra"], "abroadInboundTags": ["eu"]}]
    store = seed_configuration(tmp_path / "state.db", normalize_legacy_configuration(raw, LEGACY_ENV))

    state = store.load_state()

    assert provisioned_inbound_ids(state, state.clients[0]) == [inbound_id("extra"), inbound_id("eu")]


def test_legacy_types_project_independently_before_edits(tmp_path: Path) -> None:
    raw = legacy_configuration()
    raw["clients"] = [{"id": "123", "inbound_tags": [], "abroad_inbound_tags": None}]
    raw["default_client_abroad_inbound_tags"] = None
    store = seed_configuration(tmp_path / "state.db", normalize_legacy_configuration(raw, LEGACY_ENV))
    initial = store.snapshot()
    draft = store.snapshot().raw
    draft["subscriptionTypes"][profile_id("default")]["inboundIds"].reverse()
    draft["subscriptionTypes"][profile_id("default")]["profileTitle"] = "New title"

    store.commit(draft, expected_revision=initial.revision.id, actor="Owner", description="Edit default")
    state = store.load_state()

    assert state.subscription_types[profile_id("default")].inbound_ids == [inbound_id("extra"), inbound_id("eu")]
    assert effective_inbound_ids(state, state.clients[0], profile_id("default")) == []
    assert effective_inbound_ids(state, state.clients[0], profile_id("abroad")) == [
        inbound_id("eu"),
        inbound_id("extra"),
    ]
    assert subscription_metadata(state, profile_id("default")).profile_title == "New title"
    assert subscription_metadata(state, profile_id("abroad")).profile_title == "Test (Abroad)"
    assert store.read_revision(initial.revision.id) == initial
    assert store.list_revisions(record=("client", client_id("123")), limit=10) == [initial.revision]


def test_legacy_delivery_metadata_is_copied_to_each_subscription(tmp_path: Path) -> None:
    metadata = {
        "profileTitle": "VPN",
        "profileUpdateInterval": 3,
        "profileWebPageUrl": "https://example.test/info",
        "subscriptionUserinfo": "total=150",
        "supportUrl": "https://example.test/help",
        "happProviderId": "provider",
        "announce": "Scheduled maintenance",
        "routing": "happ://routing/onadd/eyJhIjogMX0=",
        "routingEnable": True,
    }
    raw = normalize_legacy_configuration({"subscription": metadata}, {})
    state = seed_configuration(tmp_path / "state.db", raw).load_state()

    assert subscription_metadata(state, profile_id("default")).model_dump(by_alias=True, exclude_none=True) == metadata
    assert subscription_metadata(state, profile_id("abroad")).model_dump(by_alias=True, exclude_none=True) == {
        key: value
        for key, value in {**metadata, "profileTitle": "VPN (Abroad)", "routingEnable": False}.items()
        if key != "routing"
    }


def test_imports_intermediate_metadata_without_overwriting_type_fields(tmp_path: Path) -> None:
    raw = {
        "subscription_types": {
            "default": {"label": "Основная", "inboundTags": [], "profile_update_interval": 4},
            "abroad": {"label": "Abroad", "inboundTags": [], "support_url": None},
            "work": {"label": "Work", "inboundTags": [], "announce": "Internal"},
        },
        "subscription": {
            "profileUpdateInterval": 3,
            "supportUrl": "${{ env.HELP_URL }}",
            "announce": "Maintenance",
        },
    }
    store = seed_configuration(
        tmp_path / "state.db", normalize_legacy_configuration(raw, {"HELP_URL": "https://example.test/help"})
    )
    initial = store.snapshot()

    store.update_subscription("announce", None, actor="Telegram", description="Announcement cleared")

    state = store.load_state()
    assert store.read_revision(initial.revision.id) == initial
    assert subscription_metadata(state, profile_id("default")).profile_update_interval == 4
    assert subscription_metadata(state, profile_id("default")).announce is None
    assert subscription_metadata(state, profile_id("abroad")).profile_update_interval == 3
    assert subscription_metadata(state, profile_id("abroad")).support_url is None
    assert subscription_metadata(state, profile_id("abroad")).announce == "Maintenance"
    assert subscription_metadata(state, profile_id("work")).support_url == "https://example.test/help"
    assert subscription_metadata(state, profile_id("work")).announce == "Internal"


@pytest.mark.parametrize("cleared_routing", [None, ""])
def test_clearing_default_routing_removes_its_mode(tmp_path: Path, cleared_routing: str | None) -> None:
    work = {"label": "Work", "inboundTags": [], "routing": "work policy", "routingEnable": False}
    store = seed_store(
        tmp_path / "state.db",
        {
            "subscriptionTypes": {
                "default": {"label": "Основная", "inboundTags": [], "routing": "main policy", "routing_enable": True},
                "work": work,
            }
        },
    )

    store.update_subscription("routing", cleared_routing, actor="Telegram", description="Routing cleared")

    types = store.snapshot().raw["subscriptionTypes"]
    assert types[profile_id("default")] == {"code": "default", "label": "Основная", "inboundIds": []}
    assert types[profile_id("work")] == {
        "code": "work",
        "label": "Work",
        "inboundIds": [],
        "routing": "work policy",
        "routingEnable": False,
    }


@pytest.mark.parametrize(
    ("types", "overrides", "error"),
    [
        ({"travel": {"label": "Travel", "inboundTags": []}}, {}, "must include default"),
        (
            {"default": {"label": "Default", "inboundTags": []}, "foo/bar": {"label": "Travel", "inboundTags": []}},
            {},
            "should match pattern",
        ),
        ({"default": {"label": "Default", "inboundTags": []}}, {"travel": []}, "unknown subscription type"),
    ],
)
def test_invalid_subscription_types_do_not_publish(tmp_path: Path, types: dict, overrides: dict, error: str) -> None:
    store = seed_store(tmp_path / "state.db", {})
    initial = store.snapshot()
    invalid = {
        "subscriptionTypes": {
            profile_id(code): {"code": code, "label": p["label"], "inboundIds": []} for code, p in types.items()
        },
        "clients": [
            {
                "id": client_id("1"),
                "xuiEmail": "1",
                "subId": "client-token",
                "subscriptionInbounds": {profile_id(code): ids for code, ids in overrides.items()},
            }
        ],
    }

    with pytest.raises(StateValidationError, match=error):
        store.commit(invalid, expected_revision=initial.revision.id, actor="Owner", description="Invalid")

    assert store.snapshot() == initial


def test_legacy_client_keeps_implicit_subscription_alias(tmp_path: Path) -> None:
    raw = normalize_legacy_configuration({"clients": [{"id": "123", "comment": "Existing"}]}, {})
    store = seed_configuration(tmp_path / "state.db", raw)
    [client] = store.load_state().clients

    assert client.effective_sub_id == "123"
    assert client.legacy_subscription_ids == {"123"}


def test_legacy_templates_are_resolved_once_in_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "state.db"
    raw = legacy_configuration()
    raw["nodes"][0]["host"] = "${{ env.NODE_HOST }}"
    raw["nodes"][0]["port"] = "${{ env.NODE_PORT }}"
    raw["subscription"] = {"profileTitle": "${{ env.PROFILE_TITLE }}"}
    environment = {
        **LEGACY_ENV,
        "NODE_HOST": "resolved.example.test",
        "NODE_PORT": "443",
        "PROFILE_TITLE": "base64:UmVzb2x2ZWQ=",
    }
    store = seed_configuration(path, normalize_legacy_configuration(raw, environment))
    initial = store.snapshot()
    monkeypatch.setenv("EU_API_TOKEN", "changed-api-token")
    monkeypatch.setenv("PROFILE_TITLE", "Changed")

    store.update_subscription("announce", "Maintenance", actor="Telegram", description="Announcement updated")
    reopened = ControlPlaneStore(path)
    loaded = reopened.load_state()

    assert reopened.read_revision(initial.revision.id) == initial
    assert loaded.nodes[0].host == "resolved.example.test"
    assert loaded.nodes[0].port == 443
    assert loaded.nodes[0].api_token == "eu-token"
    assert subscription_metadata(loaded, profile_id("default")).profile_title == "base64:UmVzb2x2ZWQ="
    assert subscription_metadata(loaded, profile_id("abroad")).profile_title == "Resolved (Abroad)"
    assert subscription_metadata(loaded, profile_id("default")).announce == "Maintenance"


def test_legacy_import_rejects_unresolved_environment_variable() -> None:
    with pytest.raises(MigrationError, match="EU_API_TOKEN"):
        normalize_legacy_configuration(legacy_configuration(), {})


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda state: state["nodes"][0]["inbounds"].append(
                {"tag": "extra", "label": "Duplicate", "xuiInboundId": 2}
            ),
            "duplicate inbound tag",
        ),
        (lambda state: state.update({"defaultClientInboundTags": ["missing"]}), "unknown inbound tag"),
        (lambda state: state.update({"defaultClientAbroadInboundTags": ["missing"]}), "unknown inbound tag"),
        (
            lambda state: state.update({"clients": [{"id": "123", "abroadInboundTags": ["missing"]}]}),
            "unknown inbound tag",
        ),
        (
            lambda state: state.update({"clients": [{"id": "123", "inboundTags": ["missing"]}]}),
            "unknown inbound tag",
        ),
        (
            lambda state: state.update({"clients": [{"id": "123", "inboundTags": ["eu", "eu"]}]}),
            "duplicate inbound identity",
        ),
        (
            lambda state: state.update(
                {"externalInbounds": [{"tag": "extra", "label": "EU", "uri": "vless://example#EU"}]}
            ),
            "duplicate inbound label",
        ),
    ],
)
def test_rejects_invalid_legacy_inbound_assignments(mutate: Callable[[RawConfiguration], None], expected: str) -> None:
    raw = legacy_configuration()
    mutate(raw)

    with pytest.raises(MigrationError, match=expected):
        normalize_legacy_configuration(raw, LEGACY_ENV)


def test_legacy_import_rejects_unsupported_persisted_field_names() -> None:
    raw = legacy_configuration()
    raw["subscription"] = {"profile-title": "base64:VGVzdA=="}

    with pytest.raises(MigrationError, match="extra_forbidden"):
        normalize_legacy_configuration(raw, LEGACY_ENV)


@pytest.mark.parametrize("relative_path", ["state.db", "missing/state.db"])
def test_verify_ready_rejects_uninitialized_paths(tmp_path: Path, relative_path: str) -> None:
    path = tmp_path / relative_path
    (tmp_path / "nodes.json").write_text("[]", encoding="utf-8")

    with pytest.raises(StateValidationError) as error:
        ControlPlaneStore(path).verify_ready()

    assert error.value.file_path == path
    assert not path.exists()


def test_verify_ready_accepts_initialized_database(tmp_path: Path) -> None:
    store = seed_store(tmp_path / "state.db", {})

    store.verify_ready()


def test_client_writes_update_current_state_and_revision(tmp_path: Path) -> None:
    raw = normalize_legacy_configuration(legacy_configuration(), LEGACY_ENV)
    store = seed_configuration(tmp_path / "state.db", raw)
    initial = store.snapshot()
    existing_nodes = store.load_nodes()
    existing_clients = store.load_state().clients
    added = ClientRecord(id=client_id("123"), xuiEmail="123", comment="Test", subId="legacy")

    raw = store.snapshot().raw
    raw["clients"].append(added.model_dump(by_alias=True, exclude_none=True))
    store.commit(raw, expected_revision=initial.revision.id, actor="Owner", description="Add client")

    current = store.snapshot()
    assert store.load_state().clients == [*existing_clients, added]
    assert store.load_nodes() == existing_nodes
    assert current.revision.id == initial.revision.id + 1
    assert store.read_revision(initial.revision.id) == initial


def test_invalid_client_assignment_does_not_publish(tmp_path: Path) -> None:
    store = seed_store(tmp_path / "state.db", {})
    initial = store.snapshot()
    invalid = ClientRecord(
        id=client_id("123"),
        xuiEmail="123",
        subId="secret",
        subscriptionInbounds={profile_id("default"): [inbound_id("unknown")]},
    )

    with pytest.raises(StateValidationError, match="unknown inbound"):
        store.commit(
            {**initial.raw, "clients": [invalid.model_dump(by_alias=True)]},
            expected_revision=initial.revision.id,
            actor="Owner",
            description="Invalid assignment",
        )

    assert store.snapshot() == initial
    assert store.list_revisions() == [initial.revision]


def test_inbound_flags_round_trip_through_storage(tmp_path: Path) -> None:
    raw = legacy_configuration()
    raw["externalInbounds"][0].update(critical=True, outage=True)
    store = seed_configuration(tmp_path / "state.db", normalize_legacy_configuration(raw, LEGACY_ENV))

    loaded = store.load_state()

    assert (loaded.nodes[0].inbounds[0].critical, loaded.nodes[0].inbounds[0].outage) == (False, False)
    assert (loaded.external_inbounds[0].critical, loaded.external_inbounds[0].outage) == (True, True)


def test_same_telegram_update_leaves_history_unchanged(tmp_path: Path) -> None:
    store = seed_store(tmp_path / "state.db", {"subscription": {"announce": "Same"}})
    initial = store.snapshot()

    store.update_subscription("announce", "Same", actor="Telegram", description="Repeated delivery")

    assert store.snapshot() == initial
    assert store.list_revisions() == [initial.revision]


def test_subscription_type_order_is_saved_and_restored(tmp_path: Path) -> None:
    types = {
        "default": {"label": "Default", "inboundTags": []},
        "work": {"label": "Work", "inboundTags": []},
    }
    store = seed_store(tmp_path / "state.db", {"subscriptionTypes": types})
    initial = store.snapshot()
    reordered = {**initial.raw, "subscriptionTypes": dict(reversed(initial.raw["subscriptionTypes"].items()))}

    changed = store.commit(reordered, expected_revision=initial.revision.id, actor="Owner", description="Reorder")

    assert changed.id != initial.revision.id
    assert list(store.load_state().subscription_types) == [profile_id("work"), profile_id("default")]

    restored = store.commit(
        initial.raw,
        expected_revision=changed.id,
        actor="Owner",
        description="Restore",
        restored_from=initial.revision.id,
    )
    assert restored.id == changed.id + 1
    assert list(store.load_state().subscription_types) == [profile_id("default"), profile_id("work")]


def test_client_override_update_preserves_resolved_tags_and_explicit_empty_list(tmp_path: Path) -> None:
    raw = legacy_configuration()
    raw["clients"] = [{"id": "123", "inboundTags": ["${{ env.ONLY_TAG }}"], "abroadInboundTags": ["extra"]}]
    store = seed_configuration(
        tmp_path / "state.db", normalize_legacy_configuration(raw, {**LEGACY_ENV, "ONLY_TAG": "eu"})
    )
    [client] = store.load_state().clients
    assignments = {profile_id("default"): [inbound_id("extra"), inbound_id("eu")], profile_id("abroad"): []}
    updated = client.model_copy(update={"subscription_inbounds": assignments})

    snap = store.snapshot()
    snap.raw["clients"] = [updated.model_dump(by_alias=True, exclude_none=True)]
    store.commit(snap.raw, expected_revision=snap.revision.id, actor="Owner", description="Update overrides")

    assert store.load_state().clients == [updated]
    assert store.snapshot().raw["clients"][0]["subscriptionInbounds"] == assignments


def test_stale_edit_cannot_overwrite_published_telegram_change(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    store = seed_store(path, {})
    initial = store.snapshot()
    peer = ControlPlaneStore(path)
    peer.update_subscription("announce", "Published", actor="Telegram", description="Update")
    newest = store.snapshot()

    with pytest.raises(RevisionConflictError) as error:
        store.commit(
            initial.raw,
            expected_revision=initial.revision.id,
            actor="Owner",
            description="Old draft",
        )

    assert error.value.current_revision == newest.revision.id
    assert store.snapshot() == newest
    assert store.list_revisions(before=newest.revision.id, limit=1) == [initial.revision]


@pytest.mark.parametrize("committed", [False, True])
def test_reopens_with_matching_current_and_history_after_process_exit(tmp_path: Path, committed: bool) -> None:
    path = tmp_path / "state.db"
    store = seed_store(path, {"subscription": {"announce": "Stable"}})
    stable = store.snapshot()

    child = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

from vpn_control_plane.data import ControlPlaneStore

connect = sqlite3.connect

class InterruptedConnection(sqlite3.Connection):
    def commit(self):
        if sys.argv[2] == 'True':
            super().commit()
        os._exit(91)

def connect_for_publication(*args, **kwargs):
    return connect(*args, **kwargs, factory=InterruptedConnection)

store = ControlPlaneStore(Path(sys.argv[1]))
raw = store.snapshot().raw
next(p for p in raw['subscriptionTypes'].values() if p['code']=='default')['announce'] = 'In flight'
with patch.object(sqlite3, 'connect', connect_for_publication):
    store.commit(
        raw, expected_revision=int(sys.argv[3]), actor='Owner', description='In-flight change', apply=True,
    )
""",
            str(path),
            str(committed),
            str(stable.revision.id),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert child.returncode == 91, child.stderr
    reopened = ControlPlaneStore(path)
    reopened.verify_ready()
    new_id = stable.revision.id + 1
    latest = reopened.snapshot()
    assert reopened.read_revision(stable.revision.id) == stable
    if committed:
        assert latest.revision.id == new_id
        assert latest.raw["subscriptionTypes"][profile_id("default")]["announce"] == "In flight"
        assert reopened.list_revisions(limit=2) == [latest.revision, stable.revision]
        assert reopened.read_application(new_id) == {"status": "unverified", "results": []}
    else:
        assert latest == stable
        assert reopened.read_revision(new_id) is None
        assert reopened.read_application(new_id) is None


def test_startup_recovers_uncommitted_sqlite_pages_after_process_exit(tmp_path: Path) -> None:
    store = seed_store(tmp_path / "state.db", {"subscription": {"announce": "Published"}})
    published = store.snapshot()
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size=2")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE config_revision SET snapshot_ciphertext=randomblob(4000000)")
os._exit(0)
""",
            str(store.data_file),
        ],
        check=True,
    )
    assert Path(f"{store.data_file}-journal").is_file()

    store.verify_ready()

    assert store.snapshot() == published
    assert store.read_revision(published.revision.id) == published
