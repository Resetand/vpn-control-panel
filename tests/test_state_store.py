from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

import pytest

from vpn_control_plane.data import (
    ClientRecord,
    ControlPlaneStore,
    RevisionConflictError,
    StateValidationError,
    SubscriptionMetadata,
    effective_inbound_tags,
    normalize_subscription_types,
    provisioned_inbound_tags,
    subscription_metadata,
)


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def valid_state() -> dict[str, object]:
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
                "comment": "Kirill",
                "subId": "personal-token",
                "legacySubId": "123456789",
            }
        ],
        "defaultClientInboundTags": ["eu", "extra"],
        "subscription": {"profileTitle": "base64:VGVzdA==", "happProviderId": "GP7N53Lz", "routingEnable": True},
    }


def test_loads_valid_state_and_normalizes_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    write_json(tmp_path / "data.json", valid_state())

    state = ControlPlaneStore(tmp_path / "data.json").load_state()

    assert state.nodes[0].base_path == "/panel/"
    assert state.nodes[0].api_token == "eu-token"
    assert state.nodes[0].xui_fallback_client_email == "node-fallback@example.test"
    assert state.nodes[0].inbounds[0].xui_inbound_id == 1
    assert state.nodes[0].inbounds[0].xui_fallback_client_email == "inbound-fallback@example.test"
    assert state.external_inbounds[0].tag == "extra"
    assert state.clients[0].effective_sub_id == "personal-token"
    assert state.clients[0].legacy_subscription_ids == {"123456789"}
    assert effective_inbound_tags(state, state.clients[0]) == ["eu", "extra"]
    assert state.subscription_types["default"].profile_title == "base64:VGVzdA=="
    assert state.subscription_types["default"].happ_provider_id == "GP7N53Lz"
    assert state.subscription_types["abroad"].happ_provider_id == "GP7N53Lz"
    assert state.subscription_types["default"].routing_enable is True


def test_load_state_picks_up_atomic_data_file_replacement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    data_file = tmp_path / "data.json"
    write_json(data_file, valid_state())
    store = ControlPlaneStore(data_file)

    assert store.load_state().clients[0].comment == "Kirill"

    replacement = tmp_path / "data.json.new"
    state = valid_state()
    state["clients"] = [{"id": "123", "comment": "Updated", "subId": "updated-token"}]
    write_json(replacement, state)
    os.replace(replacement, data_file)

    assert store.load_state().clients[0].comment == "Updated"


def test_client_inbound_tags_override_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    state = valid_state()
    state["clients"] = [{"id": "123", "comment": "Override", "inboundTags": ["extra"]}]
    write_json(tmp_path / "data.json", state)

    loaded = ControlPlaneStore(tmp_path / "data.json").load_state()

    assert effective_inbound_tags(loaded, loaded.clients[0]) == ["extra"]


@pytest.mark.parametrize(
    ("global_abroad", "client_fields", "expected"),
    [
        (None, {}, ["eu", "extra"]),
        (None, {"inboundTags": ["extra"]}, ["eu", "extra"]),
        (["extra"], {}, ["extra"]),
        (["extra"], {"inboundTags": ["eu"]}, ["extra"]),
        (["extra"], {"abroadInboundTags": ["eu"]}, ["eu"]),
        (None, {"inboundTags": ["extra"], "abroadInboundTags": ["eu"]}, ["eu"]),
    ],
)
def test_abroad_inbound_tags_fall_back_from_client_to_global_abroad_to_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    global_abroad: list[str] | None,
    client_fields: dict[str, object],
    expected: list[str],
) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    state = valid_state()
    state["clients"] = [{"id": "123", "comment": "Client", **client_fields}]
    if global_abroad is not None:
        state["defaultClientAbroadInboundTags"] = global_abroad
    write_json(tmp_path / "data.json", state)

    loaded = ControlPlaneStore(tmp_path / "data.json").load_state()

    assert effective_inbound_tags(loaded, loaded.clients[0], "abroad") == expected


def test_provisioned_inbound_tags_cover_regular_and_abroad_sets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    state = valid_state()
    state["clients"] = [{"id": "123", "comment": "Client", "inboundTags": ["extra"], "abroadInboundTags": ["eu"]}]
    write_json(tmp_path / "data.json", state)

    loaded = ControlPlaneStore(tmp_path / "data.json").load_state()

    assert provisioned_inbound_tags(loaded, loaded.clients[0]) == ["extra", "eu"]


def test_legacy_types_project_independently_before_edits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    legacy = valid_state()
    legacy["clients"] = [{"id": "123", "inbound_tags": [], "abroad_inbound_tags": None}]
    legacy["default_client_abroad_inbound_tags"] = None
    path = tmp_path / "latest.json"
    write_json(path, legacy)
    store = ControlPlaneStore(path)
    initial = store.snapshot()

    draft = normalize_subscription_types(initial.raw)
    draft["subscriptionTypes"]["default"]["inboundTags"].reverse()
    draft["subscriptionTypes"]["default"]["profileTitle"] = "New title"
    store.commit(draft, expected_revision=initial.revision.id, actor="Owner", description="Edit default")

    state = store.load_state()
    assert state.subscription_types["default"].inbound_tags == ["extra", "eu"]
    assert effective_inbound_tags(state, state.clients[0]) == []
    assert effective_inbound_tags(state, state.clients[0], "abroad") == ["eu", "extra"]
    assert subscription_metadata(state, "default").profile_title == "New title"
    assert subscription_metadata(state, "abroad").profile_title == "Test (Abroad)"
    assert store.read_revision(initial.revision.id) == initial
    assert initial.raw == legacy
    assert store.list_revisions(record=("client", "123"), limit=10) == [initial.revision]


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
    state = ControlPlaneStore(tmp_path / "latest.json").validate_raw({"subscription": metadata})

    assert subscription_metadata(state, "default").model_dump(by_alias=True, exclude_none=True) == metadata
    assert subscription_metadata(state, "abroad").model_dump(by_alias=True, exclude_none=True) == {
        key: value
        for key, value in {**metadata, "profileTitle": "VPN (Abroad)", "routingEnable": False}.items()
        if key != "routing"
    }


def test_imports_intermediate_metadata_without_overwriting_type_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HELP_URL", "https://example.test/help")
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
    path = tmp_path / "latest.json"
    write_json(path, raw)
    store = ControlPlaneStore(path)
    initial = store.snapshot()

    store.update_subscription("announce", None, actor="Telegram", description="Announcement cleared")

    state = store.load_state()
    saved = store.snapshot().raw
    assert "subscription" not in saved
    assert saved["subscription_types"]["work"]["supportUrl"] == "${{ env.HELP_URL }}"
    assert store.read_revision(initial.revision.id) == initial
    assert initial.raw == raw
    assert subscription_metadata(state, "default").profile_update_interval == 4
    assert subscription_metadata(state, "default").announce is None
    assert subscription_metadata(state, "abroad").profile_update_interval == 3
    assert subscription_metadata(state, "abroad").support_url is None
    assert subscription_metadata(state, "abroad").announce == "Maintenance"
    assert subscription_metadata(state, "work").support_url == "https://example.test/help"
    assert subscription_metadata(state, "work").announce == "Internal"


@pytest.mark.parametrize("cleared_routing", [None, ""])
def test_clearing_default_routing_removes_its_mode(tmp_path: Path, cleared_routing: str | None) -> None:
    path = tmp_path / "latest.json"
    work = {"label": "Work", "inboundTags": [], "routing": "work policy", "routingEnable": False}
    write_json(
        path,
        {
            "subscriptionTypes": {
                "default": {"label": "Основная", "inboundTags": [], "routing": "main policy", "routing_enable": True},
                "work": work,
            },
        },
    )
    store = ControlPlaneStore(path)

    store.update_subscription("routing", cleared_routing, actor="Telegram", description="Routing cleared")

    types = store.snapshot().raw["subscriptionTypes"]
    assert types["default"] == {"label": "Основная", "inboundTags": []}
    assert types["work"] == work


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
def test_subscription_type_references_are_validated(
    tmp_path: Path, types: object, overrides: object, error: str
) -> None:
    raw = {"subscriptionTypes": types, "clients": [{"id": "1", "subscriptionInbounds": overrides}]}
    with pytest.raises(StateValidationError, match=error):
        ControlPlaneStore(tmp_path / "latest.json").validate_raw(raw)


def test_legacy_client_without_subscription_id_keeps_client_id_alias() -> None:
    client = ClientRecord.model_validate({"id": "123", "comment": "Existing"})

    assert client.effective_sub_id == "123"
    assert client.legacy_subscription_ids == {"123"}


def test_resolves_env_templates_in_any_json_string_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NODE_HOST", "resolved.example.test")
    monkeypatch.setenv("NODE_PORT", "443")
    monkeypatch.setenv("NODE_API_TOKEN", "api-token")
    monkeypatch.setenv("PROFILE_TITLE", "base64:UmVzb2x2ZWQ=")
    state = valid_state()
    state["nodes"] = [
        {
            "id": 1,
            "host": "${{ env.NODE_HOST }}",
            "port": "${{ env.NODE_PORT }}",
            "basePath": "panel",
            "apiToken": "${{ env.NODE_API_TOKEN }}",
            "inbounds": [{"tag": "eu", "label": "EU", "xuiInboundId": 1}],
        }
    ]
    state["subscription"] = {"profileTitle": "${{ env.PROFILE_TITLE }}"}
    write_json(tmp_path / "data.json", state)

    loaded = ControlPlaneStore(tmp_path / "data.json").load_state()

    assert loaded.nodes[0].host == "resolved.example.test"
    assert loaded.nodes[0].port == 443
    assert loaded.nodes[0].base_path == "/panel/"
    assert loaded.nodes[0].api_token == "api-token"
    assert subscription_metadata(loaded, "default").profile_title == "base64:UmVzb2x2ZWQ="
    assert subscription_metadata(loaded, "abroad").profile_title == "Resolved (Abroad)"


def test_rejects_unresolved_env_template_with_file_context(tmp_path: Path) -> None:
    write_json(tmp_path / "data.json", valid_state())

    with pytest.raises(StateValidationError) as error:
        ControlPlaneStore(tmp_path / "data.json").load_state()

    message = str(error.value)
    assert "data.json" in message
    assert "EU_API_TOKEN" in message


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
            lambda state: state.update(
                {"clients": [{"id": "123", "comment": "Bad", "abroadInboundTags": ["missing"]}]}
            ),
            "unknown inbound tag",
        ),
        (
            lambda state: state.update({"clients": [{"id": "123", "comment": "Bad", "inboundTags": ["missing"]}]}),
            "unknown inbound tag",
        ),
        (
            lambda state: state.update({"clients": [{"id": "123", "comment": "Bad", "inboundTags": ["eu", "eu"]}]}),
            "duplicate inbound tag",
        ),
    ],
)
def test_rejects_invalid_tag_references(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutate: object,
    expected: str,
) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    state = valid_state()
    mutate(state)  # type: ignore[operator]
    write_json(tmp_path / "data.json", state)

    with pytest.raises(StateValidationError) as error:
        ControlPlaneStore(tmp_path / "data.json").load_state()

    assert expected in str(error.value)


def test_rejects_old_persisted_field_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    state = valid_state()
    state["subscription"] = {"profile-title": "base64:VGVzdA=="}
    write_json(tmp_path / "data.json", state)

    with pytest.raises(StateValidationError) as error:
        ControlPlaneStore(tmp_path / "data.json").load_state()

    assert "profile-title" in str(error.value)


def test_verify_ready_rejects_missing_data_file_parent_directory(tmp_path: Path) -> None:
    missing_file = tmp_path / "missing" / "data.json"

    with pytest.raises(StateValidationError) as error:
        ControlPlaneStore(missing_file).verify_ready()

    assert "data file parent directory does not exist" in str(error.value)


def test_verify_ready_rejects_missing_required_file_even_when_old_files_exist(tmp_path: Path) -> None:
    write_json(tmp_path / "nodes.json", [])
    write_json(tmp_path / "clients.json", [])
    write_json(tmp_path / "inbounds.json", [])
    write_json(tmp_path / "subscription.json", {})

    with pytest.raises(StateValidationError) as error:
        ControlPlaneStore(tmp_path / "data.json").verify_ready()

    message = str(error.value)
    assert "data.json" in message
    assert "required data file is missing" in message


def test_verify_ready_accepts_existing_data_file(tmp_path: Path) -> None:
    write_json(tmp_path / "data.json", valid_state())

    ControlPlaneStore(tmp_path / "data.json").verify_ready()


def test_atomic_client_write_replaces_full_state_with_valid_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    write_json(tmp_path / "data.json", valid_state())
    store = ControlPlaneStore(tmp_path / "data.json")

    store.save_clients([ClientRecord(id="123", comment="Test", subId="legacy")])

    saved = json.loads((tmp_path / "data.json").read_text(encoding="utf-8"))
    assert saved["clients"] == [{"id": "123", "comment": "Test", "subId": "legacy"}]
    assert saved["nodes"][0]["inbounds"][0]["xuiInboundId"] == 1
    assert list(tmp_path.glob(".data.json.*.tmp")) == []


def test_invalid_serialized_client_is_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    original = valid_state()
    write_json(tmp_path / "data.json", original)

    with pytest.raises(StateValidationError):
        ControlPlaneStore(tmp_path / "data.json").save_clients([{"id": "", "comment": "bad"}])  # type: ignore[list-item]

    assert json.loads((tmp_path / "data.json").read_text(encoding="utf-8")) == original


def test_subscription_metadata_defaults_are_valid() -> None:
    assert SubscriptionMetadata() == SubscriptionMetadata.model_validate({})


def test_inbound_labels_must_be_unique_across_nodes_and_external_inbounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    state = valid_state()
    state["externalInbounds"] = [{"tag": "extra", "label": "EU", "uri": "vless://example#EU"}]
    write_json(tmp_path / "data.json", state)

    with pytest.raises(StateValidationError, match="duplicate inbound label"):
        ControlPlaneStore(tmp_path / "data.json").load_state()


def test_inbound_flags_default_to_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    state = valid_state()
    state["externalInbounds"] = [
        {"tag": "extra", "label": "Extra", "uri": "vless://example#Extra", "critical": True, "outage": True}
    ]
    write_json(tmp_path / "data.json", state)

    loaded = ControlPlaneStore(tmp_path / "data.json").load_state()

    assert (loaded.nodes[0].inbounds[0].critical, loaded.nodes[0].inbounds[0].outage) == (False, False)
    assert (loaded.external_inbounds[0].critical, loaded.external_inbounds[0].outage) == (True, True)


def test_first_snapshot_and_edits_preserve_raw_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "resolved-value")
    monkeypatch.setenv("PROFILE_TITLE", "base64:VGVzdA==")
    original = valid_state()
    original["subscription"] = {"profileTitle": "${{ env.PROFILE_TITLE }}"}
    path = tmp_path / "latest.json"
    write_json(path, original)
    store = ControlPlaneStore(path)

    store.verify_ready()
    initial = store.snapshot()
    store.update_subscription("announce", "Maintenance", actor="Telegram", description="Announcement updated")
    reopened = ControlPlaneStore(path)

    assert reopened.read_revision(initial.revision.id) == initial
    assert initial.raw == original
    saved = json.loads(path.read_bytes())
    assert saved["nodes"] == original["nodes"]
    assert "subscription" not in saved
    assert saved["subscriptionTypes"]["default"]["announce"] == "Maintenance"
    assert saved["subscriptionTypes"]["default"]["profileTitle"] == "${{ env.PROFILE_TITLE }}"
    assert "base64:VGVzdA==" not in path.read_text(encoding="utf-8")
    assert subscription_metadata(reopened.load_state(), "default").profile_title == "base64:VGVzdA=="
    assert subscription_metadata(reopened.load_state(), "abroad").profile_title == "Test (Abroad)"
    assert [revision.actor for revision in reopened.list_revisions()] == ["Telegram", "Система"]


def test_no_op_leaves_current_file_and_history_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "latest.json"
    path.write_text('{"subscription": {"announce": "Same"}, "clients": []}', encoding="utf-8")
    store = ControlPlaneStore(path)
    baseline = store.snapshot()
    before = path.read_bytes()

    result = store.commit(
        normalize_subscription_types({"clients": [], "subscription": {"announce": "Same"}}),
        expected_revision=baseline.revision.id,
        actor="Owner",
        description="Same",
    )
    store.update_subscription("announce", "Same", actor="Telegram", description="Same")

    assert path.read_bytes() == before
    assert store.list_revisions() == [result] == [baseline.revision]


def test_subscription_type_order_is_saved_and_restored(tmp_path: Path) -> None:
    path = tmp_path / "latest.json"
    types = {
        "default": {"label": "Default", "inboundTags": []},
        "work": {"label": "Work", "inboundTags": []},
    }
    write_json(path, {"subscriptionTypes": types})
    store = ControlPlaneStore(path)
    initial = store.snapshot()
    reordered = {"subscriptionTypes": {"work": types["work"], "default": types["default"]}}

    changed = store.commit(reordered, expected_revision=initial.revision.id, actor="Owner", description="Reorder")
    assert changed.id != initial.revision.id
    assert list(store.load_state().subscription_types) == ["work", "default"]

    restored = store.restore(initial.raw)
    assert restored.id != changed.id
    assert list(store.load_state().subscription_types) == ["default", "work"]


def test_client_override_update_preserves_unedited_environment_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EU_API_TOKEN", "eu-token")
    monkeypatch.setenv("ONLY_TAG", "eu")
    original = valid_state()
    original["clients"] = [{"id": "123", "inboundTags": ["${{ env.ONLY_TAG }}"], "abroadInboundTags": ["extra"]}]
    path = tmp_path / "latest.json"
    write_json(path, original)
    store = ControlPlaneStore(path)
    client = store.load_clients()[0]

    updated = client.model_copy(update={"subscription_inbounds": {"default": ["extra", "eu"], "abroad": []}})
    store.save_clients([updated])

    assert store.snapshot().raw["clients"][0]["subscriptionInbounds"] == {
        "default": ["extra", "${{ env.ONLY_TAG }}"],
        "abroad": [],
    }
    assert store.load_clients() == [updated]


def test_stale_write_cannot_overwrite_manual_replacement(tmp_path: Path) -> None:
    path = tmp_path / "latest.json"
    write_json(path, {})
    store = ControlPlaneStore(path)
    initial = store.snapshot()
    manual = {"subscription": {"announce": "Manual"}}
    replacement = tmp_path / "data.json.new"
    write_json(replacement, manual)
    os.replace(replacement, path)

    with pytest.raises(RevisionConflictError) as error:
        store.commit({}, expected_revision=initial.revision.id, actor="Owner", description="Old draft")

    external = store.snapshot()
    assert external.raw == manual
    assert error.value.current_revision == external.revision.id
    assert external.revision.actor == "Внешнее изменение"
    assert store.list_revisions() == [external.revision, initial.revision]


def test_two_store_instances_cannot_commit_the_same_revision(tmp_path: Path) -> None:
    path = tmp_path / "latest.json"
    write_json(path, {})
    store = ControlPlaneStore(path)
    initial = store.snapshot().revision.id
    both_writers = Barrier(2, timeout=10)

    def try_commit(announcement: str) -> bool:
        writer = ControlPlaneStore(path)
        both_writers.wait()
        try:
            writer.commit(
                {"subscription": {"announce": announcement}},
                expected_revision=initial,
                actor="Owner",
                description="Announcement updated",
            )
        except RevisionConflictError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(try_commit, ["First", "Second"])) == [False, True]

    assert len(store.list_revisions()) == 2
    assert subscription_metadata(store.load_state(), "default").announce in {"First", "Second"}


def test_history_indexes_old_snapshots_without_blocking_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "latest.json"
    write_json(path, {})
    store = ControlPlaneStore(path)
    initial = store.snapshot().revision
    store.update_subscription("announce", "Before indexing", actor="Telegram", description="Announcement changed")
    head = store.snapshot().revision
    entered, release = Event(), Event()
    old_reads = []
    read_bytes = Path.read_bytes

    def pause_old_snapshot(file: Path) -> bytes:
        if file == tmp_path / f"{initial.id}.json":
            old_reads.append(file)
            entered.set()
            assert release.wait(10)
        return read_bytes(file)

    monkeypatch.setattr(Path, "read_bytes", pause_old_snapshot)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first_page = executor.submit(store.list_revisions, limit=1)
        try:
            assert entered.wait(5)
            writer = executor.submit(
                store.update_subscription, "announce", "While indexing", actor="Telegram", description="Changed"
            )
            writer.result(timeout=5)
        finally:
            release.set()
        assert first_page.result(timeout=5) == [head]

    assert [revision.id for revision in store.list_revisions(limit=1)] == [head.id + 1]
    assert store.list_revisions(before=head.id, limit=1) == [initial]
    assert len(old_reads) == 1


@pytest.mark.parametrize("installed_revision", [False, True])
def test_reopens_with_matching_current_and_history_after_process_exit(tmp_path: Path, installed_revision: bool) -> None:
    path = tmp_path / "latest.json"
    write_json(path, {})
    store = ControlPlaneStore(path)
    initial = store.snapshot()
    stable = store.commit(
        {"subscription": {"announce": "Stable"}},
        expected_revision=initial.revision.id,
        actor="Owner",
        description="Stable",
    )
    assert store.list_revisions(limit=1) == [stable]

    child = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import sys
from pathlib import Path
from vpn_control_plane.data import ControlPlaneStore

path = Path(sys.argv[1])
link = os.link

def interrupted_link(source, destination, **kwargs):
    if destination == path.parent / f"{int(sys.argv[3]) + 1}.json":
        if sys.argv[2] == 'True':
            link(source, destination, **kwargs)
        os._exit(91)
    link(source, destination, **kwargs)

os.link = interrupted_link
store = ControlPlaneStore(path)
store.commit({'subscription': {'announce': 'In flight'}}, expected_revision=int(sys.argv[3]),
             actor='Owner', description='In-flight change')
""",
            str(path),
            str(installed_revision),
            str(stable.id),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert child.returncode == 91, child.stderr
    reopened = ControlPlaneStore(path)
    reopened.verify_ready()
    current = reopened.snapshot()
    expected_announcement = "In flight" if installed_revision else "Stable"
    expected_revision = stable.id + installed_revision
    assert current.raw == {"subscription": {"announce": expected_announcement}}
    assert [revision.id for revision in reopened.list_revisions()] == list(range(expected_revision, 0, -1))
    assert current.revision.description == ("In-flight change" if installed_revision else "Stable")
    confirmed = reopened.read_revision(stable.id)
    assert confirmed is not None
    assert confirmed.raw["subscription"]["announce"] == "Stable"


def test_numbered_files_are_raw_and_latest_is_one_relative_link(tmp_path: Path) -> None:
    path = tmp_path / "data" / "latest.json"
    path.parent.mkdir()
    original = b'{"clients": [], "nodes": []}\n'
    path.write_bytes(original)
    store = ControlPlaneStore(path)
    first = store.snapshot()
    assert path.readlink() == Path("1.json")
    assert (path.parent / "1.json").read_bytes() == original
    second = store.commit({"clients": []}, expected_revision=first.revision.id, actor="Owner", description="Edit")
    assert path.readlink() == Path("2.json")
    assert json.loads(path.read_bytes()) == {"clients": []}
    assert path.samefile(path.parent / "2.json")
    assert (path.parent / "2.json").stat().st_mode & 0o222 == 0
    moved = tmp_path / "relocated"
    path.parent.rename(moved)
    reopened = ControlPlaneStore(moved / "latest.json")
    restored = reopened.restore(first.raw)
    assert restored.id == second.id + 1
    assert (moved / "latest.json").readlink() == Path("3.json")
    assert (moved / "1.json").read_bytes() == original
    assert reopened.read_revision(2).raw == {"clients": []}
