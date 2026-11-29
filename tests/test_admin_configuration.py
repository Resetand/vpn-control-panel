from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient

from storage import seed_store
from vpn_control_plane.admin.configuration import Change, differences, edit_configuration
from vpn_control_plane.app import create_app
from vpn_control_plane.config import Settings
from vpn_control_plane.data import (
    ClientRecord,
    ControlPlaneState,
    ControlPlaneStore,
    ExternalSubscriptionRecord,
    NodeRecord,
)
from vpn_control_plane.data.legacy import normalize_legacy_configuration
from vpn_control_plane.external_subscriptions.cache import ResolvedExternalInbound
from vpn_control_plane.external_subscriptions.service import ExternalSubscriptionService
from vpn_control_plane.sync import ClientSyncReport, ClientSyncService
from vpn_control_plane.xui import XuiInbound


@pytest.fixture
def panel(tmp_path: Path) -> Iterator[TestClient]:
    state = {
        "clients": [{"id": "router", "subId": "router-capability"}, {"id": "guest", "inboundTags": []}],
        "defaultClientInboundTags": ["a", "b"],
        "externalInbounds": [{"tag": t, "label": t.upper(), "uri": f"ss://private-{t}"} for t in ("a", "b")],
        "subscription": {"announce": "Initial"},
    }
    path = tmp_path / "control-plane.db"
    seed_store(path, state, token_salt="synthetic-salt")
    settings = Settings.model_validate(
        {
            "VPN_DATA_FILE": path,
            "VPN_ADMIN_PASSWORD_HASH": PasswordHasher().hash("test-password"),
            "VPN_TELEGRAM_ADMIN_IDS": "1",
            "VPN_SUBSCRIPTION_TOKEN_SALT": "synthetic-salt",
            "VPN_SUBSCRIPTION_ROUTE": "/s/",
        }
    )
    # No lifespan: this suite exercises real persistence/HTTP without background provider calls.
    client = TestClient(create_app(settings, start_telegram=False), base_url="https://testserver")
    client.headers["origin"] = "https://testserver"
    login = client.post("/admin/api/login", json={"password": "test-password"})
    client.headers["x-csrf-token"] = login.json()["csrfToken"]
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def typed_panel(panel: TestClient, tmp_path: Path) -> TestClient:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    current = store.snapshot()
    raw = current.raw
    raw["clients"][1]["subscriptionInbounds"] = {"default": [], "work": []}
    raw["subscriptionTypes"] = {
        "default": {"label": "Default", "inboundTags": ["a", "b"]},
        "abroad": {"label": "Abroad", "inboundTags": ["a"], "routingEnable": False},
        "work": {"label": "Work", "inboundTags": ["b"]},
    }
    store.commit(raw, expected_revision=current.revision.id, actor="Owner", description="Subscription types")
    return panel


def test_typed_draft_cascades_renamed_and_deleted_inbounds(typed_panel: TestClient) -> None:
    baseline = typed_panel.get("/admin/api/state").raise_for_status().json()
    draft = {
        "revision": baseline["revision"],
        "changes": [
            {"kind": "client", "key": "router", "data": {"subscriptionInbounds": {"work": ["a", "b"]}}},
            {"kind": "inbound", "key": "b", "data": {"tag": "new"}},
            {"kind": "delete-inbound", "key": "a", "replacement": "new"},
        ],
    }

    preview = typed_panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()

    assert preview["effective"] == {
        "guest": {"default": [], "abroad": ["new"], "work": []},
        "router": {"default": ["new"], "abroad": ["new"], "work": ["new"]},
    }
    assert preview["affected"] == [
        {"id": "guest", "profiles": ["abroad"]},
        {"id": "router", "profiles": ["default", "abroad", "work"]},
    ]
    assert typed_panel.get("/admin/api/state").json() == baseline
    saved = typed_panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    assert saved["revision"] == baseline["revision"] + 1
    assert typed_panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json() == saved


def test_typed_draft_rebases_disjoint_fields_and_client_overrides(typed_panel: TestClient) -> None:
    revision = typed_panel.get("/admin/api/state").json()["revision"]
    draft = {
        "revision": revision,
        "changes": [
            {
                "kind": "settings",
                "data": {"subscriptionTypes": {"work": {"profileTitle": "Work VPN", "announce": "Work notice"}}},
            },
            {"kind": "client", "key": "router", "data": {"subscriptionInbounds": {"work": ["a"]}}},
        ],
    }
    independent = {
        "revision": revision,
        "changes": [
            {
                "kind": "settings",
                "data": {
                    "subscriptionTypes": {
                        "work": {"profileUpdateInterval": 6},
                        "default": {"announce": "Personal notice"},
                    }
                },
            },
            {"kind": "client", "key": "router", "data": {"subscriptionInbounds": {"default": []}}},
        ],
    }

    typed_panel.post("/admin/api/draft/commit", json=independent).raise_for_status()
    preview = typed_panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    typed_panel.post("/admin/api/draft/commit", json=draft).raise_for_status()
    state = typed_panel.get("/admin/api/state").raise_for_status().json()

    assert preview["affected"] == [{"id": "guest", "profiles": ["work"]}, {"id": "router", "profiles": ["work"]}]
    assert state["config"]["subscriptionTypes"]["work"] == {
        "label": "Work",
        "inboundTags": ["b"],
        "profileTitle": "Work VPN",
        "announce": "Work notice",
        "profileUpdateInterval": 6,
    }
    assert state["config"]["subscriptionTypes"]["default"]["announce"] == "Personal notice"
    assert state["config"]["clients"][0]["subscriptionInbounds"] == {"default": [], "work": ["a"]}


def test_delivery_selects_only_requested_type_and_distinguishes_empty_override(typed_panel: TestClient) -> None:
    state = typed_panel.get("/admin/api/state").raise_for_status().json()
    delivery = "/admin/api/clients/guest/delivery"

    assert typed_panel.get(delivery, params={"typeId": "work"}).raise_for_status().json() == {
        "url": state["links"]["guest"]["work"],
        "labels": [],
        "missing": [],
    }
    assert typed_panel.get(delivery, params={"typeId": "unknown"}).status_code == 404
    typed_panel.post(
        "/admin/api/changes",
        json={
            "revision": state["revision"],
            "kind": "client",
            "key": "guest",
            "data": {"subscriptionInbounds": {"work": None}},
        },
    ).raise_for_status()

    assert typed_panel.get(delivery, params={"typeId": "work"}).raise_for_status().json()["labels"] == ["B"]
    assert typed_panel.get(delivery).raise_for_status().json()["labels"] == []


def test_change_and_restore_actual_subscription(panel: TestClient) -> None:
    initial = panel.get("/admin/api/state").json()
    assert "uri" not in initial["config"]["externalInbounds"][0]
    assert "subId" not in initial["config"]["clients"][0]
    edit = {"revision": initial["revision"], "kind": "delete-inbound", "key": "a", "replacement": "b"}
    preview = panel.post("/admin/api/preview", json=edit).json()
    assert preview["affected"] == [
        {"id": "guest", "profiles": ["abroad"]},
        {"id": "router", "profiles": ["default", "abroad"]},
    ]
    assert "private-a" not in json.dumps(preview)
    applied = panel.post("/admin/api/changes", json=edit)
    assert applied.status_code == 200, applied.text
    check = panel.get("/admin/api/clients/router/delivery").json()
    assert check["labels"] == ["B"]
    assert check["url"] == initial["links"]["router"]["default"]
    response = panel.get("/s/router-capability", headers={"Accept": "text/plain"})
    assert response.is_success
    body = base64.b64decode(response.content).decode()
    assert "private-b" in body and "private-a" not in body
    restored = panel.post(
        "/admin/api/changes",
        json={
            "kind": "restore",
            "revision": applied.json()["revision"],
            "version": initial["revision"],
        },
    )
    assert restored.json()["revision"] > applied.json()["revision"]
    assert panel.get("/admin/api/clients/router/delivery").json()["labels"] == ["A", "B"]


def test_restoring_imported_revision_uses_saved_title_independent_of_environment(
    panel: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_PROFILE_TITLE", "Legacy profile")
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    initial = store.snapshot()
    legacy = normalize_legacy_configuration({"subscription": {"profile_title": "${{ env.TEST_PROFILE_TITLE }}"}})
    old = store.commit(legacy, expected_revision=initial.revision.id, actor="Owner", description="Legacy title")
    edit = {
        "revision": old.id,
        "kind": "settings",
        "data": {"subscriptionTypes": {"default": {"profileTitle": "Edited"}}},
    }

    preview = panel.post("/admin/api/preview", json=edit).raise_for_status().json()
    assert preview["changes"] == [
        {"path": "subscriptionTypes/default/profileTitle", "before": "Legacy profile", "after": "Edited"},
    ]
    saved = panel.post("/admin/api/changes", json=edit).raise_for_status().json()
    history = panel.get(f"/admin/api/history/{saved['revision']}").raise_for_status().json()
    assert history["changes"] == preview["changes"]
    assert history["typeLabels"].keys() == {"default", "abroad"}
    panel.post(
        "/admin/api/changes",
        json={"kind": "restore", "revision": saved["revision"], "version": old.id},
    ).raise_for_status()
    monkeypatch.setenv("TEST_PROFILE_TITLE", "Title after restore")

    types = panel.get("/admin/api/state").raise_for_status().json()["config"]["subscriptionTypes"]
    assert types["default"]["profileTitle"] == "Legacy profile"
    assert types["abroad"]["profileTitle"] == "Legacy profile (Abroad)"
    historical = store.read_revision(old.id)
    assert historical is not None and historical.raw == legacy


def test_restore_applies_configured_type_order(typed_panel: TestClient, tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    initial = store.snapshot()
    raw = initial.raw.copy()
    types = raw["subscriptionTypes"]
    raw["subscriptionTypes"] = {type_id: types[type_id] for type_id in ("work", "default", "abroad")}
    reordered = store.commit(raw, expected_revision=initial.revision.id, actor="Owner", description="Order")
    draft = {"revision": reordered.id, "changes": [{"kind": "restore", "version": initial.revision.id}]}

    preview = typed_panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    assert [change["path"] for change in preview["changes"]] == ["subscriptionTypes"]
    saved = typed_panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()

    assert saved["revision"] == reordered.id + 1
    state = typed_panel.get("/admin/api/state").raise_for_status().json()
    assert list(state["config"]["subscriptionTypes"]) == ["default", "abroad", "work"]
    assert typed_panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json() == saved


def test_concurrent_client_and_announcement_then_stale_edit(panel: TestClient, tmp_path: Path) -> None:
    revision = panel.get("/admin/api/state").json()["revision"]
    applied = panel.post(
        "/admin/api/changes",
        json={
            "revision": revision,
            "kind": "client",
            "requestId": "c360ec08-945d-47b5-a451-83665ba80566",
            "data": {"comment": "Phone"},
        },
    )
    created = applied.json()["key"]
    change = {
        "revision": revision,
        "kind": "settings",
        "data": {"subscriptionTypes": {"default": {"announce": "Ready"}}},
    }
    response = panel.post("/admin/api/changes", json=change)
    assert response.is_success
    noop = panel.post("/admin/api/changes", json={**change, "revision": response.json()["revision"]})
    assert noop.json()["revision"] == response.json()["revision"]
    conflict = panel.post(
        "/admin/api/changes",
        json={**change, "data": {"subscriptionTypes": {"default": {"announce": "Lost edit"}}}},
    )
    assert conflict.status_code == 409
    state = panel.get("/admin/api/state").json()
    assert created in state["effective"]
    assert "subscription" not in state["config"]
    assert state["config"]["subscriptionTypes"]["default"]["announce"] == "Ready"
    assert state["config"]["subscriptionTypes"]["abroad"]["announce"] == "Initial"
    assert "subscription" not in ControlPlaneStore(tmp_path / "control-plane.db").snapshot().raw


def test_scoped_restore_preserves_new_clients(panel: TestClient) -> None:
    baseline = panel.get("/admin/api/state").json()["revision"]
    set_tags = panel.post(
        "/admin/api/changes",
        json={
            "kind": "client",
            "key": "router",
            "revision": baseline,
            "data": {"subscriptionInbounds": {"abroad": []}},
        },
    ).json()
    result = panel.post(
        "/admin/api/changes",
        json={
            "kind": "client",
            "revision": set_tags["revision"],
            "requestId": "c360ec08-945d-47b5-a451-83665ba80566",
            "data": {"comment": "Second"},
        },
    ).json()
    panel.post(
        "/admin/api/changes",
        json={"kind": "restore", "version": baseline, "clientId": "router", "revision": result["revision"]},
    ).raise_for_status()
    state = panel.get("/admin/api/state").json()
    assert result["key"] in state["effective"]
    assert state["effective"]["router"]["abroad"] == ["a", "b"]


def test_missing_inbound_cannot_create_broken_configuration(panel: TestClient) -> None:
    baseline = panel.get("/admin/api/state").json()["revision"]
    bad = panel.post(
        "/admin/api/changes", json={"kind": "delete-inbound", "key": "a", "replacement": "absent", "revision": baseline}
    )
    assert bad.status_code == 422
    assert panel.get("/admin/api/state").json()["revision"] == baseline


def test_history_redacts_imported_secrets_and_rename_preserves_assignments() -> None:
    raw = {
        "nodes": [
            {
                "id": 1,
                "host": "localhost",
                "port": 8888,
                "api_token": "test-private",
                "inbounds": [{"tag": "one", "label": "One", "xui_inbound_id": 1}],
            }
        ],
        "external_inbounds": [{"tag": "two", "label": "Two", "uri": "ss://synthetic-private"}],
        "clients": [{"id": "client", "sub_id": "synthetic-secret", "abroad_inbound_tags": ["one"]}],
        "default_client_inbound_tags": ["one", "two"],
        "subscription": {"support_url": "https://support.example.test/synthetic-support-token"},
    }
    raw = normalize_legacy_configuration(raw)
    diff = json.dumps([entry.public() for entry in differences({}, raw)])
    for secret in ("synthetic-private", "synthetic-secret", "test-private", "synthetic-support-token"):
        assert secret not in diff
    change = Change(revision=1, kind="inbound", key="one", data={"tag": "new"})
    updated, _ = edit_configuration(raw, change, client_id="unused", subscription_id="unused")
    assert updated["subscriptionTypes"]["default"]["inboundTags"] == ["new", "two"]
    assert updated["clients"][0]["subscriptionInbounds"]["abroad"] == ["new"]
    assert updated["nodes"][0]["inbounds"][0]["xuiInboundId"] == 1
    assert updated["externalInbounds"][0]["tag"] == "two"


def test_edit_matches_normalized_node_id_and_keeps_equivalent_raw_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PANEL_ID", "01")
    monkeypatch.setenv("PANEL_PORT", "443")
    raw = {
        "nodes": [
            {
                "id": "${{ env.PANEL_ID }}",
                "host": "node.example.test",
                "port": "${{ env.PANEL_PORT }}",
                "base_path": "panel",
                "api_token": "synthetic",
            }
        ]
    }
    raw = normalize_legacy_configuration(raw)
    change = Change(revision=1, kind="node", key="1", data={"port": 443, "basePath": "/panel/", "label": "Node"})

    updated, key = edit_configuration(raw, change, client_id="unused", subscription_id="unused")

    assert key == "1"
    assert updated["nodes"] == [{**raw["nodes"][0], "label": "Node"}]


def test_inbound_rename_matches_normalized_tag_and_preserves_other_assignments(tmp_path: Path) -> None:
    raw = {
        "external_inbounds": [
            {"tag": " old ", "label": "Old", "uri": "ss://synthetic-old"},
            {"tag": " other ", "label": "Other", "uri": "ss://synthetic-other"},
        ],
        "default_client_inbound_tags": [" other ", " old "],
        "clients": [{"id": " client ", "abroad_inbound_tags": [" old "]}],
    }
    raw = normalize_legacy_configuration(raw)
    change = Change(revision=1, kind="inbound", key="old", data={"tag": "new"})

    updated, key = edit_configuration(raw, change, client_id="unused", subscription_id="unused")

    assert key == "new"
    assert updated["subscriptionTypes"]["default"]["inboundTags"] == ["other", "new"]
    assert updated["clients"][0]["subscriptionInbounds"]["abroad"] == ["new"]
    assert ControlPlaneStore(tmp_path / "control-plane.db").validate_raw(updated).clients[0].id == "client"


def test_type_ids_that_look_like_config_fields_remain_visible_in_diffs() -> None:
    type_ids = ("clients", "api_token", "routing")
    raw = {
        "subscriptionTypes": {
            type_id: {"label": type_id, "inboundTags": []} for type_id in ("default", "abroad", *type_ids)
        },
        "externalInbounds": [{"tag": "b", "label": "B", "uri": "ss://synthetic-b"}],
        "clients": [{"id": "client"}],
    }
    change = Change(
        revision=1,
        kind="client",
        key="client",
        data={"subscriptionInbounds": {type_id: ["b"] for type_id in type_ids}},
    )

    updated, _ = edit_configuration(raw, change, client_id="unused", subscription_id="unused")

    assert {diff.public()["path"]: diff.public()["after"] for diff in differences(raw, updated)} == {
        f"clients/client/subscriptionInbounds/{type_id}": '["b"]' for type_id in type_ids
    }


def test_clearing_unset_settings_does_not_create_a_raw_difference() -> None:
    raw = normalize_legacy_configuration({"default_client_abroad_inbound_tags": None})
    change = Change(
        revision=1,
        kind="settings",
        data={"subscriptionTypes": {"default": {"routing": None, "announce": None}}},
    )

    updated, _ = edit_configuration(raw, change, client_id="unused", subscription_id="unused")

    assert differences(raw, updated) == []


@pytest.mark.parametrize(
    "data",
    [
        {"subscriptionTypes": {"default": {"routing": ["invalid"]}}},
        {"subscription": {"announce": "Legacy authoring is unavailable"}},
    ],
)
def test_invalid_settings_return_a_validation_error(panel: TestClient, data: dict[str, object]) -> None:
    revision = panel.get("/admin/api/state").json()["revision"]

    response = panel.post(
        "/admin/api/changes",
        json={
            "revision": revision,
            "kind": "settings",
            "data": data,
        },
    )

    assert response.status_code == 422
    assert panel.get("/admin/api/state").json()["revision"] == revision


@pytest.mark.parametrize("type_id", ["default", "work"])
def test_clearing_routing_also_clears_its_enable_flag(typed_panel: TestClient, type_id: str) -> None:
    current = typed_panel.get("/admin/api/state").raise_for_status().json()
    routing = "happ://routing/onadd/eyJOYW1lIjoiUlUgRGlyZWN0In0="
    edit = {
        "revision": current["revision"],
        "kind": "settings",
        "data": {
            "subscriptionTypes": {
                candidate: {"routing": routing, "routingEnable": True} for candidate in ("default", "work")
            }
        },
    }
    saved = typed_panel.post("/admin/api/changes", json=edit).raise_for_status().json()
    clear = {
        "revision": saved["revision"],
        "kind": "settings",
        "data": {"subscriptionTypes": {type_id: {"routing": None}}},
    }

    preview = typed_panel.post("/admin/api/preview", json=clear).raise_for_status().json()
    typed_panel.post("/admin/api/changes", json=clear).raise_for_status()

    assert {change["path"] for change in preview["changes"]} == {
        f"subscriptionTypes/{type_id}/routing",
        f"subscriptionTypes/{type_id}/routingEnable",
    }
    types = typed_panel.get("/admin/api/state").raise_for_status().json()["config"]["subscriptionTypes"]
    assert {"routing", "routingEnable"}.isdisjoint(types[type_id])
    other_type = "work" if type_id == "default" else "default"
    assert types[other_type]["routing"] == routing and types[other_type]["routingEnable"] is True
    assert types["abroad"]["routingEnable"] is False


def test_scoped_restore_uses_normalized_client_id_and_keeps_saved_link_ids() -> None:
    raw = {"clients": [{"id": " client ", "sub_id": "stable", "legacy_sub_id": "legacy", "comment": "Current"}]}
    historic = {"clients": [{"id": "client", "subId": "old", "comment": "Original"}]}
    raw = normalize_legacy_configuration(raw)
    historic = normalize_legacy_configuration(historic)
    change = Change(revision=2, kind="restore", version=1, clientId="client")

    updated, key = edit_configuration(raw, change, client_id="unused", subscription_id="unused", historic=historic)

    assert key == "client"
    assert updated["clients"] == [{**raw["clients"][0], "comment": "Original"}]


def test_history_shows_collection_order_when_restoring_same_records() -> None:
    first = {"id": "one", "subId": "synthetic-first-secret"}
    second = {"id": "two", "subId": "synthetic-second-secret"}

    changes = differences({"clients": [first, second]}, {"clients": [second, first]})

    assert [change.public() for change in changes] == [
        {"path": "clients", "before": '["one", "two"]', "after": '["two", "one"]'}
    ]


def test_client_creation_replay_uses_same_subscription(panel: TestClient) -> None:
    state = panel.get("/admin/api/state").json()
    body = {
        "revision": state["revision"],
        "kind": "client",
        "requestId": "05449cdb-3332-4ffa-b48c-050d720cdb31",
        "data": {"comment": "Планшет"},
    }
    first = panel.post("/admin/api/changes", json=body)
    first.raise_for_status()
    second = panel.post("/admin/api/changes", json=body)
    second.raise_for_status()
    assert first.json()["key"] == second.json()["key"]
    assert first.json()["revision"] == second.json()["revision"]
    assert len(panel.get("/admin/api/state").json()["config"]["clients"]) == len(state["config"]["clients"]) + 1


def test_history_pages_an_existing_journal_and_resolves_record_identities(
    panel: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "control-plane.db"
    store = ControlPlaneStore(path)
    monkeypatch.setenv("HISTORY_CLIENT", " phone ")
    monkeypatch.setenv("HISTORY_TAG", " extra ")
    original = store.snapshot()
    raw = original.raw
    raw["clients"].append({"id": "${{env.HISTORY_CLIENT}}", "comment": "Before"})
    raw["external_inbounds"] = raw.pop("externalInbounds")
    raw["external_inbounds"].append({"tag": "${{ env.HISTORY_TAG }}", "label": "Extra", "uri": "ss://private"})
    raw = normalize_legacy_configuration(raw)
    added = store.commit(raw, expected_revision=original.revision.id, actor="Owner", description="Added")
    raw["clients"][-1]["comment"] = "After"
    raw["externalInbounds"][-1]["label"] = "Extra renamed"
    edited = store.commit(raw, expected_revision=added.id, actor="Owner", description="Edited")
    store.update_subscription("announce", "Later", actor="Telegram", description="Metadata only")

    for scope in ({"clientId": "phone"}, {"tag": "extra"}):
        first = panel.get("/admin/api/history", params={**scope, "limit": 1}).raise_for_status().json()
        assert [item["revision"] for item in first["items"]] == [edited.id]
        assert first["nextBefore"] == edited.id
        second = (
            panel.get("/admin/api/history", params={**scope, "limit": 1, "before": first["nextBefore"]})
            .raise_for_status()
            .json()
        )
        assert [item["revision"] for item in second["items"]] == [added.id]
        assert second["nextBefore"] is None

    monkeypatch.setenv("HISTORY_CLIENT", "renamed-phone")
    renamed = panel.get("/admin/api/history", params={"clientId": "renamed-phone"}).raise_for_status().json()
    assert renamed["items"] == []


def test_draft_projects_linked_changes_without_publishing_and_commits_once(
    panel: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    applications: list[tuple[ControlPlaneState | None, ControlPlaneState | None]] = []

    async def sync(
        service: ClientSyncService, *, previous: ControlPlaneState | None, current: ControlPlaneState | None
    ) -> ClientSyncReport:
        applications.append((previous, current))
        return ClientSyncReport(node_results={7: True})

    monkeypatch.setattr(ClientSyncService, "sync", sync)
    published = panel.get("/admin/api/state").json()
    client_id = "05449cdb33324ffab48c050d720cdb31"
    draft = {
        "revision": published["revision"],
        "changes": [
            {"kind": "settings", "data": {"subscriptionTypes": {"default": {"inboundTags": ["new", "a"]}}}},
            {"kind": "node", "data": {"id": 7, "host": "node.example.test", "port": 443, "apiToken": "staged-private"}},
            {"kind": "inbound", "data": {"nodeId": 7, "xuiInboundId": 17, "tag": "new", "label": "New"}},
            {"kind": "client", "requestId": "05449cdb-3332-4ffa-b48c-050d720cdb31", "data": {"comment": "Draft"}},
            {"kind": "client", "key": client_id, "data": {"comment": "Draft final"}},
        ],
    }

    response = panel.post("/admin/api/draft/preview", json=draft)
    response.raise_for_status()
    preview = response.json()

    assert preview["keys"] == [None, "7", "new", client_id, client_id]
    assert preview["effective"][client_id]["default"] == ["new", "a"]
    assert preview["links"] == published["links"]
    assert preview["config"]["nodes"][0]["inbounds"][0]["xuiInboundId"] == 17
    assert "staged-private" not in response.text
    assert panel.get("/admin/api/state").json() == published
    assert panel.get(f"/admin/api/clients/{client_id}/delivery").status_code == 404
    assert applications == []

    saved = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    replay = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()

    assert saved["revision"] == published["revision"] + 1
    assert saved["keys"] == preview["keys"]
    assert replay["revision"] == saved["revision"]
    assert len(applications) == 1
    before, after = applications[0]
    assert before is not None and before.nodes == []
    assert after is not None and after.nodes[0].id == 7
    assert panel.get("/admin/api/state").json()["links"][client_id]["default"]


def test_draft_that_reverts_its_own_changes_leaves_original_raw_file(panel: TestClient, tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    baseline = store.snapshot()
    draft = {
        "revision": baseline.revision.id,
        "changes": [
            {"kind": "node", "data": {"id": 7, "host": "node.example.test", "port": 443, "apiToken": "synthetic"}},
            {"kind": "delete-node", "key": "7"},
            {"kind": "settings", "data": {"subscriptionTypes": {"default": {"profileTitle": "Temporary"}}}},
            {"kind": "settings", "data": {"subscriptionTypes": {"default": {"profileTitle": None}}}},
        ],
    }

    preview = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    saved = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()

    assert preview["changes"] == []
    assert saved["revision"] == baseline.revision.id
    assert store.snapshot() == baseline


def test_draft_merges_unrelated_registration_and_rejects_conflicting_write(panel: TestClient, tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    draft = {
        "revision": store.snapshot().revision.id,
        "changes": [
            {"kind": "client", "key": "router", "data": {"comment": "Kitchen"}},
            {"kind": "settings", "data": {"subscriptionTypes": {"default": {"announce": "Draft announcement"}}}},
        ],
    }
    initial_preview = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    store.upsert_client(
        "telegram",
        lambda _: ClientRecord(id="telegram", subId="synthetic-telegram"),
        actor="Telegram",
        description="Client added",
    )

    rebased = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()

    assert rebased["revision"] == initial_preview["revision"] + 1
    assert "telegram" in rebased["links"]
    store.update_subscription("announce", "Telegram announcement", actor="Telegram", description="Announcement changed")
    conflict = panel.post("/admin/api/draft/commit", json={**draft, "revision": rebased["revision"]})
    assert conflict.status_code == 409
    assert store.load_state().subscription_types["default"].announce == "Telegram announcement"
    assert store.load_state().clients[0].comment == ""

    rebased_write = (
        panel.post(
            "/admin/api/draft/commit",
            json={**draft, "changes": [draft["changes"][0]]},
        )
        .raise_for_status()
        .json()
    )
    assert rebased_write["revision"] == rebased["revision"] + 2
    assert store.load_state().clients[0].comment == "Kitchen"


def test_draft_rejects_changed_inherited_assignment_even_with_same_affected_client(panel: TestClient) -> None:
    baseline = panel.get("/admin/api/state").json()["revision"]
    draft = {
        "revision": baseline,
        "changes": [{"kind": "client", "key": "router", "data": {"subscriptionInbounds": {"default": ["b"]}}}],
    }
    preview = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    assert preview["affected"] == [{"id": "router", "profiles": ["default"]}]
    new_default = (
        panel.post(
            "/admin/api/changes",
            json={
                "kind": "settings",
                "revision": baseline,
                "data": {"subscriptionTypes": {"default": {"inboundTags": ["a"]}}},
            },
        )
        .raise_for_status()
        .json()
    )

    stale = panel.post("/admin/api/draft/commit", json=draft)

    assert stale.status_code == 409
    assert panel.get("/admin/api/state").json()["revision"] == new_default["revision"]


def test_draft_rolls_back_snapshot_and_edits_it_as_one_revision(panel: TestClient) -> None:
    initial = panel.get("/admin/api/state").json()
    changed = (
        panel.post(
            "/admin/api/changes",
            json={
                "kind": "settings",
                "revision": initial["revision"],
                "data": {"subscriptionTypes": {"default": {"announce": "Live"}}},
            },
        )
        .raise_for_status()
        .json()
    )
    draft = {
        "revision": changed["revision"],
        "changes": [
            {"kind": "restore", "version": initial["revision"]},
            {"kind": "client", "key": "router", "data": {"comment": "After restore"}},
        ],
    }

    preview = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    assert preview["config"]["subscriptionTypes"]["default"]["announce"] == "Initial"
    assert panel.get("/admin/api/state").json()["config"]["subscriptionTypes"]["default"]["announce"] == "Live"

    saved = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    state = panel.get("/admin/api/state").json()

    assert state["revision"] == saved["revision"] == changed["revision"] + 1
    assert state["config"]["subscriptionTypes"]["default"]["announce"] == "Initial"
    assert state["config"]["clients"][0]["comment"] == "After restore"
    assert state["links"] == initial["links"]


def test_draft_discovery_reads_unpublished_credentials_without_updating_cache(
    panel: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    baseline = store.snapshot()
    draft = {
        "revision": baseline.revision.id,
        "changes": [
            {
                "kind": "node",
                "data": {"id": 7, "host": "node.example.test", "port": 443, "apiToken": "synthetic-token"},
            },
            {
                "kind": "provider",
                "data": {"name": "feed", "url": "https://provider.example.test/private", "updateInterval": 5},
            },
        ],
    }

    class TestNode:
        def __init__(self, node: NodeRecord, *, timeout: float) -> None:
            assert node.id == 7 and node.api_token == "synthetic-token"

        async def list_inbounds(self) -> list[XuiInbound]:
            return [
                XuiInbound(
                    id=17, protocol="vless", settings={}, stream_settings={}, sniffing={}, raw={"remark": "Entry"}
                )
            ]

        async def close(self) -> None:
            pass

    async def discover(
        service: ExternalSubscriptionService, source: ExternalSubscriptionRecord
    ) -> list[ResolvedExternalInbound]:
        assert source.url == "https://provider.example.test/private"
        return [ResolvedExternalInbound(slug="entry", label="Entry", uri="ss://synthetic", updatedAt="2026-11-28")]

    monkeypatch.setattr("vpn_control_plane.http.admin.XuiNodeClient", TestNode)
    monkeypatch.setattr(ExternalSubscriptionService, "discover", discover)

    node = panel.post("/admin/api/discover/node", json={"key": "7", "draft": draft}).raise_for_status().json()
    provider = (
        panel.post("/admin/api/discover/provider", json={"key": "feed", "query": "entry", "draft": draft})
        .raise_for_status()
        .json()
    )

    assert node["inbounds"] == [{"id": 17, "protocol": "vless", "remark": "Entry"}]
    assert provider == {"entries": [{"slug": "entry", "label": "Entry"}], "match": {"slug": "entry", "label": "Entry"}}
    assert panel.get("/admin/api/state").json()["resolved"] == {}
    assert not (tmp_path / "external_subscriptions.resolved.json").exists()
    assert store.snapshot() == baseline


@pytest.mark.parametrize("path", ["preview", "changes", "draft/preview", "draft/commit"])
def test_client_creation_requires_stable_identity(panel: TestClient, path: str) -> None:
    baseline = panel.get("/admin/api/state").json()
    operation = {"kind": "client", "data": {"comment": "Phone"}}
    payload = {"changes": [operation]} if path.startswith("draft/") else operation
    result = panel.post(f"/admin/api/{path}", json={"revision": baseline["revision"], **payload})
    assert result.status_code == 422
    assert panel.get("/admin/api/state").json() == baseline


def test_only_revisions_with_an_expected_or_recorded_application_warn(panel: TestClient) -> None:
    store = cast(FastAPI, panel.app).state.store
    state_url = "/admin/api/state"
    assert panel.get(state_url).raise_for_status().json()["application"]["status"] == "not_requested"

    store.update_subscription("announce", "hello", actor="Telegram", description="Объявление обновлено")
    assert panel.get(state_url).raise_for_status().json()["application"]["status"] == "not_requested"

    # A manual retry can also be interrupted on a revision created outside the panel.
    snap = store.snapshot()
    store.begin_application(snap.revision.id)
    assert panel.get(state_url).raise_for_status().json()["application"]["status"] == "unverified"

    # A panel save publishes the revision before applying it to external services.
    snap.raw["subscriptionTypes"]["default"]["announce"] = "changed"
    store.commit(
        snap.raw, expected_revision=snap.revision.id, actor="Владелец", description="Изменение настроек", apply=True
    )
    assert panel.get(state_url).raise_for_status().json()["application"]["status"] == "unverified"


@pytest.mark.parametrize("conflicting_publication", [False, True])
def test_panel_apply_after_concurrent_publication(
    panel: TestClient, monkeypatch: pytest.MonkeyPatch, conflicting_publication: bool
) -> None:
    store = cast(FastAPI, panel.app).state.store
    snap = store.snapshot()
    snap.raw["nodes"] = [
        {
            "id": 7,
            "host": "local.test",
            "port": 443,
            "apiToken": "test-token",
            "inbounds": [{"tag": "home", "label": "Home", "xuiInboundId": 17}],
        }
    ]
    baseline = store.commit(snap.raw, expected_revision=snap.revision.id, actor="Setup", description="Add node")
    staged_attempt = store.publication_attempt

    def publish_concurrently(revision: int) -> int:
        if conflicting_publication:
            published = store.snapshot()
            next(client for client in published.raw["clients"] if client["id"] == "router")["comment"] = "Latest"
            store.commit(published.raw, expected_revision=revision, actor="Other process", description="Edit client")
        else:
            store.update_subscription("announce", "Concurrent notice", actor="Telegram", description="New notice")
        return staged_attempt(revision)

    monkeypatch.setattr(store, "publication_attempt", publish_concurrently)
    added: list[tuple[str, list[int]]] = []

    class TestNode:
        def __init__(self, node: NodeRecord) -> None:
            pass

        async def list_inbounds(self) -> list[XuiInbound]:
            return [XuiInbound(17, "vless", {}, {"network": "tcp"}, {}, {})]

        async def list_clients(self) -> list[object]:
            return []

        async def add_client(self, payload: dict[str, str], inbound_ids: list[int]) -> None:
            added.append((payload["comment"], inbound_ids))

    monkeypatch.setattr("vpn_control_plane.sync.service.XuiNodeClient", TestNode)

    saved = (
        panel.post(
            "/admin/api/changes",
            json={
                "revision": baseline.id,
                "kind": "client",
                "key": "router",
                "data": {"subscriptionInbounds": {"default": ["home"]}},
            },
        )
        .raise_for_status()
        .json()
    )
    latest = panel.get("/admin/api/state").raise_for_status().json()

    assert latest["revision"] == saved["revision"] + 1
    if conflicting_publication:
        assert saved["applicationStatus"] == latest["application"]["status"] == "partial"
        assert added == []
        retry = panel.post("/admin/api/apply", json={}).raise_for_status().json()
        assert retry["revision"] == latest["revision"]
        assert retry["applicationStatus"] == "complete"
        assert added == [("Latest", [17])]
        store.update_subscription("announce", "After retry", actor="Telegram", description="New notice")
        assert panel.get("/admin/api/state").raise_for_status().json()["application"]["status"] == "not_requested"
    else:
        assert saved["applicationStatus"] == "complete"
        assert added == [("", [17])]
        assert latest["config"]["subscriptionTypes"]["default"]["announce"] == "Concurrent notice"


def test_failed_application_receipt_returns_the_committed_revision(panel: TestClient) -> None:
    store = cast(FastAPI, panel.app).state.store
    baseline = store.snapshot()
    with store.connection(write=True) as db:
        db.execute(
            """
            CREATE TRIGGER reject_receipt BEFORE UPDATE ON config_apply_attempt
            BEGIN SELECT RAISE(ABORT, 'could not store receipt'); END
            """
        )

    saved = (
        panel.post(
            "/admin/api/changes",
            json={
                "revision": baseline.revision.id,
                "kind": "settings",
                "data": {"subscriptionTypes": {"default": {"announce": "Published"}}},
            },
        )
        .raise_for_status()
        .json()
    )

    assert saved["applicationStatus"] == "partial"
    assert saved["application"][-1]["ok"] is False
    latest = panel.get("/admin/api/state").raise_for_status().json()
    assert latest["revision"] == saved["revision"] == baseline.revision.id + 1
    assert latest["config"]["subscriptionTypes"]["default"]["announce"] == "Published"
    assert latest["application"]["status"] == "unverified"


def test_partial_application_survives_replay_and_full_retry(panel: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    baseline = panel.get("/admin/api/state").json()
    assert baseline["application"] == {"status": "not_requested", "results": []}
    healthy = False
    calls = []

    async def sync(
        service: ClientSyncService, *, previous: ControlPlaneState | None, current: ControlPlaneState
    ) -> ClientSyncReport:
        calls.append(previous)
        return ClientSyncReport(node_results={7: healthy} if not previous or not previous.nodes else {})

    monkeypatch.setattr(ClientSyncService, "sync", sync)
    change = {
        "revision": baseline["revision"],
        "kind": "node",
        "data": {"id": 7, "host": "local.test", "port": 443, "apiToken": "test-token"},
    }
    saved = panel.post("/admin/api/changes", json=change).raise_for_status().json()
    assert saved["applicationStatus"] == "partial"
    assert saved["application"][0]["ok"] is False
    assert panel.post("/admin/api/changes", json=change).raise_for_status().json() == saved
    assert len(calls) == 1
    settings = cast(FastAPI, panel.app).state.settings
    with TestClient(create_app(settings, start_telegram=False), base_url="https://testserver") as reopened:
        reopened.cookies.update(panel.cookies)
        assert reopened.get("/admin/api/state").json()["application"]["status"] == "partial"
    assert panel.get("/admin/api/state").json()["application"] == {"status": "partial", "results": saved["application"]}
    metadata = {
        "revision": saved["revision"],
        "kind": "settings",
        "data": {"subscriptionTypes": {"default": {"announce": "Hello"}}},
    }
    new = panel.post("/admin/api/changes", json=metadata).raise_for_status().json()
    assert new["applicationStatus"] == "partial"
    healthy = True
    retry = panel.post("/admin/api/apply", json={}).raise_for_status().json()
    assert retry["revision"] == new["revision"]
    assert retry["applicationStatus"] == "complete"
    state = panel.get("/admin/api/state").json()
    assert state["revision"] == new["revision"]
    assert state["application"] == {"status": "complete", "results": retry["application"]}
    assert retry["application"][0]["ok"] is True


@pytest.mark.parametrize("delete_renamed", [False, True])
def test_draft_recreated_inbound_gets_its_own_identity(panel: TestClient, delete_renamed: bool) -> None:
    store = cast(FastAPI, panel.app).state.store

    def identity(tag: str) -> str:
        with store.connection() as db:
            return db.execute("SELECT id FROM inbound WHERE tag=?", (tag,)).fetchone()[0]

    original_id = identity("a")
    final_tag = "c" if delete_renamed else "a"
    changes = [{"kind": "inbound", "key": "a", "data": {"tag": "c"}}]
    if delete_renamed:
        changes.append({"kind": "delete-inbound", "key": "c"})
    changes.append({"kind": "inbound", "data": {"tag": final_tag, "label": "Replacement", "uri": "ss://replacement"}})
    draft = {"revision": store.snapshot().revision.id, "changes": changes}
    panel.post("/admin/api/draft/preview", json=draft).raise_for_status()
    panel.post("/admin/api/draft/commit", json=draft).raise_for_status()
    assert identity(final_tag) != original_id
    if not delete_renamed:
        assert identity("c") == original_id


@pytest.mark.parametrize("value", ["letters", "0", "-12"])
def test_invalid_telegram_id_fails_before_publication(panel: TestClient, value: str) -> None:
    store = cast(FastAPI, panel.app).state.store
    rev = store.snapshot().revision.id
    draft = {"revision": rev, "changes": [{"kind": "client", "key": "router", "data": {"telegramId": value}}]}
    assert panel.post("/admin/api/draft/preview", json=draft).status_code == 422
    assert panel.post("/admin/api/draft/commit", json=draft).status_code == 422
    assert store.snapshot().revision.id == rev


def test_multi_operation_restore_replay_preserves_added_inbound(panel: TestClient) -> None:
    store = cast(FastAPI, panel.app).state.store
    old = store.snapshot()
    store.update_subscription("announce", "changed", actor="Telegram", description="announce")
    draft = {
        "revision": store.snapshot().revision.id,
        "changes": [
            {"kind": "restore", "version": old.revision.id},
            {"kind": "inbound", "data": {"tag": "new", "label": "New", "uri": "ss://new"}},
        ],
    }
    initial = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    repeated = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    assert initial["revision"] == repeated["revision"]
    assert store.snapshot().revision.id == initial["revision"]
