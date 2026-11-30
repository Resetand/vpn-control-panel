from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import TypeAdapter

from storage import client_id, inbound_id, node_id, profile_id, seed_store
from vpn_control_plane.admin.configuration import (
    ConfigurationOperation,
    Document,
    PlannedOperation,
    differences,
    edit_operations,
)
from vpn_control_plane.app import create_app
from vpn_control_plane.config import Settings
from vpn_control_plane.data import (
    ControlPlaneState,
    ControlPlaneStore,
    ExternalSubscriptionRecord,
    NodeRecord,
)
from vpn_control_plane.data.legacy import normalize_legacy_configuration
from vpn_control_plane.data.legacy_identity import legacy_entity_id
from vpn_control_plane.external_subscriptions.cache import ResolvedExternalInbound
from vpn_control_plane.external_subscriptions.service import ExternalSubscriptionService
from vpn_control_plane.sync import ClientSyncReport, ClientSyncService
from vpn_control_plane.xui import XuiInbound

DEFAULT_ID = profile_id("default")
ABROAD_ID = profile_id("abroad")
WORK_ID = profile_id("work")
ROUTER_ID = client_id("router")
GUEST_ID = client_id("guest")
A_ID = inbound_id("a")
B_ID = inbound_id("b")
NODE_ID = node_id(7)
FEED_ID = legacy_entity_id("subscription_feed", "feed")
CREATED_ID = "05449cdb-3332-4ffa-b48c-050d720cdb31"
OTHER_ID = "c360ec08-945d-47b5-a451-83665ba80566"
NEW_INBOUND_ID = inbound_id("new")


def _command(client: TestClient, change: Document, *, preview: bool = False) -> Response:
    revision = change["revision"]
    operation = {field: value for field, value in change.items() if field != "revision"}
    path = "preview" if preview else "commit"
    return client.post(f"/admin/api/draft/{path}", json={"revision": revision, "changes": [operation]})


def _preview(client: TestClient, change: Document) -> Response:
    return _command(client, change, preview=True)


def _delivery(client: TestClient, identity: str, profile: str = DEFAULT_ID) -> Response:
    return client.get(f"/admin/api/clients/{identity}/delivery", params={"profileId": profile})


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
    raw["clients"][1]["subscriptionInbounds"] = {DEFAULT_ID: [], WORK_ID: []}
    raw["subscriptionTypes"] = {
        DEFAULT_ID: {"code": "default", "label": "Default", "inboundIds": [A_ID, B_ID]},
        ABROAD_ID: {"code": "abroad", "label": "Abroad", "inboundIds": [A_ID], "routingEnable": False},
        WORK_ID: {"code": "work", "label": "Work", "inboundIds": [B_ID]},
    }
    store.commit(raw, expected_revision=current.revision.id, actor="Owner", description="Subscription types")
    return panel


def test_typed_draft_cascades_renamed_and_deleted_inbounds(typed_panel: TestClient) -> None:
    baseline = typed_panel.get("/admin/api/state").raise_for_status().json()
    draft = {
        "revision": baseline["revision"],
        "changes": [
            {"kind": "client", "id": ROUTER_ID, "data": {"subscriptionInbounds": {WORK_ID: [A_ID, B_ID]}}},
            {"kind": "inbound", "id": B_ID, "data": {"label": "Renamed"}},
            {"kind": "delete-inbound", "id": A_ID, "replacement": B_ID},
        ],
    }

    preview = typed_panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()

    assert preview["effective"] == {
        GUEST_ID: {DEFAULT_ID: [], ABROAD_ID: [B_ID], WORK_ID: []},
        ROUTER_ID: {DEFAULT_ID: [B_ID], ABROAD_ID: [B_ID], WORK_ID: [B_ID]},
    }
    assert {row["id"]: row["profiles"] for row in preview["affected"]} == {
        GUEST_ID: [ABROAD_ID],
        ROUTER_ID: [DEFAULT_ID, ABROAD_ID, WORK_ID],
    }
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
                "data": {"subscriptionTypes": {WORK_ID: {"profileTitle": "Work VPN", "announce": "Work notice"}}},
            },
            {"kind": "client", "id": ROUTER_ID, "data": {"subscriptionInbounds": {WORK_ID: [A_ID]}}},
        ],
    }
    independent = {
        "revision": revision,
        "changes": [
            {
                "kind": "settings",
                "data": {
                    "subscriptionTypes": {
                        WORK_ID: {"profileUpdateInterval": 6},
                        DEFAULT_ID: {"announce": "Personal notice"},
                    }
                },
            },
            {"kind": "client", "id": ROUTER_ID, "data": {"subscriptionInbounds": {DEFAULT_ID: []}}},
        ],
    }

    typed_panel.post("/admin/api/draft/commit", json=independent).raise_for_status()
    preview = typed_panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    typed_panel.post("/admin/api/draft/commit", json=draft).raise_for_status()
    state = typed_panel.get("/admin/api/state").raise_for_status().json()

    assert {row["id"]: row["profiles"] for row in preview["affected"]} == {
        GUEST_ID: [WORK_ID],
        ROUTER_ID: [WORK_ID],
    }
    assert state["config"]["subscriptionTypes"][WORK_ID] == {
        "code": "work",
        "label": "Work",
        "inboundIds": [B_ID],
        "profileTitle": "Work VPN",
        "announce": "Work notice",
        "profileUpdateInterval": 6,
    }
    assert state["config"]["subscriptionTypes"][DEFAULT_ID]["announce"] == "Personal notice"
    assert state["config"]["clients"][0]["subscriptionInbounds"] == {DEFAULT_ID: [], WORK_ID: [A_ID]}


def test_delivery_selects_only_requested_type_and_distinguishes_empty_override(typed_panel: TestClient) -> None:
    state = typed_panel.get("/admin/api/state").raise_for_status().json()

    assert _delivery(typed_panel, GUEST_ID, WORK_ID).raise_for_status().json() == {
        "url": state["links"][GUEST_ID][WORK_ID],
        "labels": [],
        "missing": [],
    }
    assert _delivery(typed_panel, GUEST_ID, str(uuid4())).status_code == 404
    _command(
        typed_panel,
        {
            "revision": state["revision"],
            "kind": "client",
            "id": GUEST_ID,
            "data": {"subscriptionInbounds": {WORK_ID: None}},
        },
    ).raise_for_status()

    assert _delivery(typed_panel, GUEST_ID, WORK_ID).raise_for_status().json()["labels"] == ["B"]
    assert _delivery(typed_panel, GUEST_ID).raise_for_status().json()["labels"] == []


def test_change_and_restore_actual_subscription(panel: TestClient) -> None:
    initial = panel.get("/admin/api/state").json()
    assert initial["config"]["externalInbounds"][0]["uri"] == "ss://private-a"
    assert "subId" not in initial["config"]["clients"][0]
    edit = {"revision": initial["revision"], "kind": "delete-inbound", "id": A_ID, "replacement": B_ID}
    preview = _preview(panel, edit).json()
    assert {row["id"]: row["profiles"] for row in preview["affected"]} == {
        GUEST_ID: [ABROAD_ID],
        ROUTER_ID: [DEFAULT_ID, ABROAD_ID],
    }
    assert "private-a" not in json.dumps(preview)
    applied = _command(panel, edit)
    assert applied.status_code == 200, applied.text
    check = _delivery(panel, ROUTER_ID).json()
    assert check["labels"] == ["B"]
    assert check["url"] == initial["links"][ROUTER_ID][DEFAULT_ID]
    response = panel.get("/s/router-capability", headers={"Accept": "text/plain"})
    assert response.is_success
    body = base64.b64decode(response.content).decode()
    assert "private-b" in body and "private-a" not in body
    restored = _command(
        panel,
        {
            "kind": "restore",
            "revision": applied.json()["revision"],
            "version": initial["revision"],
        },
    )
    assert restored.json()["revision"] > applied.json()["revision"]
    assert _delivery(panel, ROUTER_ID).json()["labels"] == ["A", "B"]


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
        "data": {"subscriptionTypes": {DEFAULT_ID: {"profileTitle": "Edited"}}},
    }

    preview = _preview(panel, edit).raise_for_status().json()
    assert preview["changes"] == [
        {"path": ["subscriptionTypes", DEFAULT_ID, "profileTitle"], "before": "Legacy profile", "after": "Edited"},
    ]
    saved = _command(panel, edit).raise_for_status().json()
    history = panel.get(f"/admin/api/history/{saved['revision']}").raise_for_status().json()
    assert history["changes"] == preview["changes"]
    assert history["typeLabels"].keys() == {DEFAULT_ID, ABROAD_ID}
    _command(
        panel,
        {"kind": "restore", "revision": saved["revision"], "version": old.id},
    ).raise_for_status()
    monkeypatch.setenv("TEST_PROFILE_TITLE", "Title after restore")

    types = panel.get("/admin/api/state").raise_for_status().json()["config"]["subscriptionTypes"]
    assert types[DEFAULT_ID]["profileTitle"] == "Legacy profile"
    assert types[ABROAD_ID]["profileTitle"] == "Legacy profile (Abroad)"
    historical = store.read_revision(old.id)
    assert historical is not None and historical.raw == legacy


def test_restore_applies_configured_type_order(typed_panel: TestClient, tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    initial = store.snapshot()
    raw = initial.raw.copy()
    types = raw["subscriptionTypes"]
    raw["subscriptionTypes"] = {type_id: types[type_id] for type_id in (WORK_ID, DEFAULT_ID, ABROAD_ID)}
    reordered = store.commit(raw, expected_revision=initial.revision.id, actor="Owner", description="Order")
    draft = {"revision": reordered.id, "changes": [{"kind": "restore", "version": initial.revision.id}]}

    preview = typed_panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    assert [change["path"] for change in preview["changes"]] == [["subscriptionTypes"]]
    saved = typed_panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()

    assert saved["revision"] == reordered.id + 1
    state = typed_panel.get("/admin/api/state").raise_for_status().json()
    assert list(state["config"]["subscriptionTypes"]) == [DEFAULT_ID, ABROAD_ID, WORK_ID]
    assert typed_panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json() == saved


def test_concurrent_client_and_announcement_then_stale_edit(panel: TestClient, tmp_path: Path) -> None:
    revision = panel.get("/admin/api/state").json()["revision"]
    applied = _command(
        panel,
        {
            "revision": revision,
            "kind": "create-client",
            "id": OTHER_ID,
            "data": {"comment": "Phone"},
        },
    )
    created = applied.json()["key"]
    change = {
        "revision": revision,
        "kind": "settings",
        "data": {"subscriptionTypes": {DEFAULT_ID: {"announce": "Ready"}}},
    }
    response = _command(panel, change)
    assert response.is_success
    noop = _command(panel, {**change, "revision": response.json()["revision"]})
    assert noop.json()["revision"] == response.json()["revision"]
    conflict = _command(
        panel,
        {**change, "data": {"subscriptionTypes": {DEFAULT_ID: {"announce": "Lost edit"}}}},
    )
    assert conflict.status_code == 409
    state = panel.get("/admin/api/state").json()
    assert created in state["effective"]
    assert "subscription" not in state["config"]
    assert state["config"]["subscriptionTypes"][DEFAULT_ID]["announce"] == "Ready"
    assert state["config"]["subscriptionTypes"][ABROAD_ID]["announce"] == "Initial"
    assert "subscription" not in ControlPlaneStore(tmp_path / "control-plane.db").snapshot().raw


def test_scoped_restore_preserves_new_clients(panel: TestClient) -> None:
    baseline = panel.get("/admin/api/state").json()["revision"]
    set_tags = _command(
        panel,
        {
            "kind": "client",
            "id": ROUTER_ID,
            "revision": baseline,
            "data": {"subscriptionInbounds": {ABROAD_ID: []}},
        },
    ).json()
    result = _command(
        panel,
        {
            "kind": "create-client",
            "revision": set_tags["revision"],
            "id": OTHER_ID,
            "data": {"comment": "Second"},
        },
    ).json()
    _command(
        panel,
        {"kind": "restore", "version": baseline, "clientId": ROUTER_ID, "revision": result["revision"]},
    ).raise_for_status()
    state = panel.get("/admin/api/state").json()
    assert result["key"] in state["effective"]
    assert state["effective"][ROUTER_ID][ABROAD_ID] == [A_ID, B_ID]


def test_missing_inbound_cannot_create_broken_configuration(panel: TestClient) -> None:
    baseline = panel.get("/admin/api/state").json()["revision"]
    bad = _command(panel, {"kind": "delete-inbound", "id": A_ID, "replacement": str(uuid4()), "revision": baseline})
    assert bad.status_code == 422
    assert panel.get("/admin/api/state").json()["revision"] == baseline


def _edit(raw: Document, operation: Document, *, historic: Document | None = None) -> tuple[Document, str | None]:
    command = TypeAdapter(ConfigurationOperation).validate_python(operation)
    updated, keys, _ = edit_operations(raw, [PlannedOperation(command, historic=historic)])
    return updated, keys[0]


def test_history_redacts_imported_secrets_and_rename_preserves_assignments() -> None:
    raw = normalize_legacy_configuration(
        {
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
    )
    diff = json.dumps([entry.public() for entry in differences({}, raw)])
    for secret in ("synthetic-private", "synthetic-secret", "test-private", "synthetic-support-token"):
        assert secret not in diff

    updated, key = _edit(raw, {"kind": "inbound", "id": inbound_id("one"), "data": {"label": "Renamed"}})

    assert key == inbound_id("one")
    assert updated["subscriptionTypes"][DEFAULT_ID]["inboundIds"] == [inbound_id("one"), inbound_id("two")]
    assert updated["clients"][0]["subscriptionInbounds"][ABROAD_ID] == [inbound_id("one")]
    assert updated["nodes"][0]["inbounds"][0]["xuiInboundId"] == 1
    assert updated["externalInbounds"][0]["id"] == inbound_id("two")


def test_edit_matches_imported_node_id_and_keeps_equivalent_normalized_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PANEL_ID", "01")
    monkeypatch.setenv("PANEL_PORT", "443")
    raw = normalize_legacy_configuration(
        {
            "nodes": [
                {
                    "id": "${{ env.PANEL_ID }}",
                    "host": "node.example.test",
                    "port": "${{ env.PANEL_PORT }}",
                    "base_path": "panel",
                    "api_token": "synthetic",
                }
            ],
        }
    )
    updated, key = _edit(
        raw,
        {
            "kind": "node",
            "id": node_id(1),
            "data": {"port": 443, "basePath": "/panel/", "label": "Node"},
        },
    )
    state = ControlPlaneStore(tmp_path / "control-plane.db").validate_raw(updated)

    assert key == node_id(1)
    assert state.model_dump(mode="json", by_alias=True, exclude_none=True)["nodes"] == [
        {**raw["nodes"][0], "label": "Node"}
    ]


def test_inbound_rename_matches_imported_uuid_and_preserves_other_assignments(tmp_path: Path) -> None:
    raw = normalize_legacy_configuration(
        {
            "external_inbounds": [
                {"tag": " old ", "label": "Old", "uri": "ss://synthetic-old"},
                {"tag": " other ", "label": "Other", "uri": "ss://synthetic-other"},
            ],
            "default_client_inbound_tags": [" other ", " old "],
            "clients": [{"id": " client ", "abroad_inbound_tags": [" old "]}],
        }
    )
    updated, key = _edit(raw, {"kind": "inbound", "id": inbound_id("old"), "data": {"label": "New"}})

    assert key == inbound_id("old")
    assert updated["subscriptionTypes"][DEFAULT_ID]["inboundIds"] == [inbound_id("other"), inbound_id("old")]
    assert updated["clients"][0]["subscriptionInbounds"][ABROAD_ID] == [inbound_id("old")]
    assert ControlPlaneStore(tmp_path / "control-plane.db").validate_raw(updated).clients[0].xui_email == "client"


def test_type_codes_that_look_like_config_fields_remain_visible_in_diffs() -> None:
    codes = ("clients", "api_token", "routing")
    raw = normalize_legacy_configuration(
        {
            "subscriptionTypes": {code: {"label": code, "inboundTags": []} for code in ("default", "abroad", *codes)},
            "externalInbounds": [{"tag": "b", "label": "B", "uri": "ss://synthetic-b"}],
            "clients": [{"id": "client"}],
        }
    )
    identity = client_id("client")
    updated, _ = _edit(
        raw,
        {
            "kind": "client",
            "id": identity,
            "data": {"subscriptionInbounds": {profile_id(code): [B_ID] for code in codes}},
        },
    )

    assert {tuple(diff.public()["path"]): diff.public()["after"] for diff in differences(raw, updated)} == {
        ("clients", identity, "subscriptionInbounds", profile_id(code)): [B_ID] for code in codes
    }


def test_clearing_unset_settings_does_not_create_a_raw_difference() -> None:
    raw = normalize_legacy_configuration({"default_client_abroad_inbound_tags": None})
    updated, _ = _edit(
        raw,
        {
            "kind": "settings",
            "data": {"subscriptionTypes": {DEFAULT_ID: {"routing": None, "announce": None}}},
        },
    )

    assert differences(raw, updated) == []


@pytest.mark.parametrize(
    "data",
    [
        {"subscriptionTypes": {DEFAULT_ID: {"routing": ["invalid"]}}},
        {"subscription": {"announce": "Legacy authoring is unavailable"}},
    ],
)
def test_invalid_settings_return_a_validation_error(panel: TestClient, data: dict[str, object]) -> None:
    revision = panel.get("/admin/api/state").json()["revision"]

    response = _command(
        panel,
        {
            "revision": revision,
            "kind": "settings",
            "data": data,
        },
    )

    assert response.status_code == 422
    assert panel.get("/admin/api/state").json()["revision"] == revision


@pytest.mark.parametrize("type_id", [DEFAULT_ID, WORK_ID])
def test_clearing_routing_also_clears_its_enable_flag(typed_panel: TestClient, type_id: str) -> None:
    current = typed_panel.get("/admin/api/state").raise_for_status().json()
    routing = "happ://routing/onadd/eyJOYW1lIjoiUlUgRGlyZWN0In0="
    edit = {
        "revision": current["revision"],
        "kind": "settings",
        "data": {
            "subscriptionTypes": {
                candidate: {"routing": routing, "routingEnable": True} for candidate in (DEFAULT_ID, WORK_ID)
            }
        },
    }
    saved = _command(typed_panel, edit).raise_for_status().json()
    clear = {
        "revision": saved["revision"],
        "kind": "settings",
        "data": {"subscriptionTypes": {type_id: {"routing": None}}},
    }

    preview = _preview(typed_panel, clear).raise_for_status().json()
    _command(typed_panel, clear).raise_for_status()

    assert {tuple(change["path"]) for change in preview["changes"]} == {
        ("subscriptionTypes", type_id, "routing"),
        ("subscriptionTypes", type_id, "routingEnable"),
    }
    types = typed_panel.get("/admin/api/state").raise_for_status().json()["config"]["subscriptionTypes"]
    assert {"routing", "routingEnable"}.isdisjoint(types[type_id])
    other_type = WORK_ID if type_id == DEFAULT_ID else DEFAULT_ID
    assert types[other_type]["routing"] == routing and types[other_type]["routingEnable"] is True
    assert types[ABROAD_ID]["routingEnable"] is False


def test_scoped_restore_uses_imported_client_id_and_keeps_saved_link_ids() -> None:
    raw = normalize_legacy_configuration(
        {
            "clients": [{"id": " client ", "sub_id": "stable", "legacy_sub_id": "legacy", "comment": "Current"}],
        }
    )
    historic = normalize_legacy_configuration(
        {
            "clients": [{"id": "client", "subId": "old", "comment": "Original"}],
        }
    )
    identity = client_id("client")

    updated, key = _edit(raw, {"kind": "restore", "version": 1, "clientId": identity}, historic=historic)

    assert key == identity
    assert updated["clients"] == [{**raw["clients"][0], "comment": "Original"}]


def test_history_shows_collection_order_when_restoring_same_records() -> None:
    first = {"id": ROUTER_ID, "subId": "synthetic-first-secret"}
    second = {"id": GUEST_ID, "subId": "synthetic-second-secret"}

    changes = differences({"clients": [first, second]}, {"clients": [second, first]})

    assert [change.public() for change in changes] == [
        {"path": ["clients"], "before": [ROUTER_ID, GUEST_ID], "after": [GUEST_ID, ROUTER_ID]}
    ]


def test_client_creation_replay_uses_same_subscription(panel: TestClient) -> None:
    state = panel.get("/admin/api/state").json()
    body = {
        "revision": state["revision"],
        "kind": "create-client",
        "id": CREATED_ID,
        "data": {"comment": "Планшет"},
    }
    first = _command(panel, body)
    first.raise_for_status()
    second = _command(panel, body)
    second.raise_for_status()
    assert first.json()["key"] == second.json()["key"]
    assert first.json()["revision"] == second.json()["revision"]
    clients = panel.get("/admin/api/state").raise_for_status().json()["config"]["clients"]
    assert len(clients) == len(state["config"]["clients"]) + 1
    assert next(row for row in clients if row["id"] == CREATED_ID)["xuiEmail"] == CREATED_ID.replace("-", "")


def test_client_panel_email_is_read_only_and_unique(panel: TestClient, tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    snapshot = store.snapshot()
    snapshot.raw["clients"].append(
        {
            "id": OTHER_ID,
            "xuiEmail": CREATED_ID.replace("-", ""),
            "subId": "synthetic-collision",
        }
    )
    saved = store.commit(
        snapshot.raw, expected_revision=snapshot.revision.id, actor="Owner", description="Existing email"
    )

    edit = _command(
        panel,
        {
            "revision": saved.id,
            "kind": "client",
            "id": OTHER_ID,
            "data": {"xuiEmail": "another-panel-client"},
        },
    )
    duplicate = _command(panel, {"revision": saved.id, "kind": "create-client", "id": CREATED_ID})

    assert edit.status_code == duplicate.status_code == 422
    assert store.snapshot().revision.id == saved.id


def test_history_pages_an_existing_journal_and_resolves_record_identities(
    panel: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "control-plane.db"
    store = ControlPlaneStore(path)
    monkeypatch.setenv("HISTORY_CLIENT", " phone ")
    monkeypatch.setenv("HISTORY_TAG", " extra ")
    original = store.snapshot()
    raw = original.raw
    imported = normalize_legacy_configuration(
        {
            "clients": [{"id": "${{env.HISTORY_CLIENT}}", "comment": "Before"}],
            "externalInbounds": [{"tag": "${{ env.HISTORY_TAG }}", "label": "Extra", "uri": "ss://private"}],
        }
    )
    raw["clients"].extend(imported["clients"])
    raw["externalInbounds"].extend(imported["externalInbounds"])
    added = store.commit(raw, expected_revision=original.revision.id, actor="Owner", description="Added")
    raw["clients"][-1]["comment"] = "After"
    raw["externalInbounds"][-1]["label"] = "Extra renamed"
    edited = store.commit(raw, expected_revision=added.id, actor="Owner", description="Edited")
    store.update_subscription("announce", "Later", actor="Telegram", description="Metadata only")

    for scope in ({"clientId": client_id("phone")}, {"inboundId": inbound_id("extra")}):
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
    renamed = panel.get("/admin/api/history", params={"clientId": client_id("renamed-phone")}).raise_for_status().json()
    assert renamed["items"] == []


def test_draft_projects_linked_changes_without_publishing_and_commits_once(
    panel: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    applications: list[tuple[ControlPlaneState | None, ControlPlaneState | None]] = []

    async def sync(
        service: ClientSyncService, *, previous: ControlPlaneState | None, current: ControlPlaneState | None
    ) -> ClientSyncReport:
        applications.append((previous, current))
        return ClientSyncReport(node_results={NODE_ID: True})

    monkeypatch.setattr(ClientSyncService, "sync", sync)
    published = panel.get("/admin/api/state").json()
    client_id = CREATED_ID
    draft = {
        "revision": published["revision"],
        "changes": [
            {"kind": "settings", "data": {"subscriptionTypes": {DEFAULT_ID: {"inboundIds": [NEW_INBOUND_ID, A_ID]}}}},
            {
                "kind": "create-node",
                "id": NODE_ID,
                "data": {"host": "node.example.test", "port": 443, "apiToken": "staged-private"},
            },
            {
                "kind": "create-inbound",
                "id": NEW_INBOUND_ID,
                "data": {"nodeId": NODE_ID, "xuiInboundId": 17, "label": "New"},
            },
            {"kind": "create-client", "id": CREATED_ID, "data": {"comment": "Draft"}},
            {"kind": "client", "id": client_id, "data": {"comment": "Draft final"}},
        ],
    }

    response = panel.post("/admin/api/draft/preview", json=draft)
    response.raise_for_status()
    preview = response.json()

    assert preview["keys"] == [None, NODE_ID, NEW_INBOUND_ID, client_id, client_id]
    assert preview["effective"][client_id][DEFAULT_ID] == [NEW_INBOUND_ID, A_ID]
    assert preview["links"] == published["links"]
    assert preview["config"]["nodes"][0]["inbounds"][0]["xuiInboundId"] == 17
    assert "staged-private" not in response.text
    assert panel.get("/admin/api/state").json() == published
    assert _delivery(panel, client_id).status_code == 404
    assert applications == []

    saved = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    replay = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()

    assert saved["revision"] == published["revision"] + 1
    assert saved["keys"] == preview["keys"]
    assert replay["revision"] == saved["revision"]
    assert len(applications) == 1
    before, after = applications[0]
    assert before is not None and before.nodes == []
    assert after is not None and after.nodes[0].id == NODE_ID
    assert panel.get("/admin/api/state").json()["links"][client_id][DEFAULT_ID]


def test_draft_that_reverts_its_own_changes_leaves_original_raw_file(panel: TestClient, tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    baseline = store.snapshot()
    draft = {
        "revision": baseline.revision.id,
        "changes": [
            {
                "kind": "create-node",
                "id": NODE_ID,
                "data": {"host": "node.example.test", "port": 443, "apiToken": "synthetic"},
            },
            {"kind": "delete-node", "id": NODE_ID},
            {"kind": "settings", "data": {"subscriptionTypes": {DEFAULT_ID: {"profileTitle": "Temporary"}}}},
            {"kind": "settings", "data": {"subscriptionTypes": {DEFAULT_ID: {"profileTitle": None}}}},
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
            {"kind": "client", "id": ROUTER_ID, "data": {"comment": "Kitchen"}},
            {"kind": "settings", "data": {"subscriptionTypes": {DEFAULT_ID: {"announce": "Draft announcement"}}}},
        ],
    }
    initial_preview = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    registered = store.reserve_client(comment="Telegram", telegram_id="42", generate_token=lambda: "synthetic-telegram")

    rebased = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()

    assert rebased["revision"] == initial_preview["revision"] + 1
    assert registered.id in rebased["links"]
    store.update_subscription("announce", "Telegram announcement", actor="Telegram", description="Announcement changed")
    conflict = panel.post("/admin/api/draft/commit", json={**draft, "revision": rebased["revision"]})
    assert conflict.status_code == 409
    assert store.load_state().subscription_types[DEFAULT_ID].announce == "Telegram announcement"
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


def test_static_link_update_replays_and_rejects_a_stale_replacement(panel: TestClient, tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    initial = store.snapshot().revision.id
    uri = "vpn://synthetic-update"
    draft = {"kind": "inbound", "id": A_ID, "data": {"uri": uri}, "revision": initial}
    store.update_subscription("announce", "Concurrent announcement", actor="Telegram", description="Announcement")

    saved = _command(panel, draft).raise_for_status().json()["revision"]

    assert _command(panel, draft).raise_for_status().json()["revision"] == saved
    assert _command(panel, {**draft, "data": {"uri": "ss://synthetic-stale"}}).status_code == 409
    state = store.load_state()
    assert next(row for row in state.external_inbounds if row.id == A_ID).uri == uri
    assert state.subscription_types[DEFAULT_ID].announce == "Concurrent announcement"
    history = panel.get(f"/admin/api/history/{saved}", params={"inboundId": A_ID}).raise_for_status().json()
    assert history["changes"] == [{"path": ["externalInbounds", A_ID, "uri"], "before": "••••", "after": "••••"}]


def test_draft_rejects_changed_inherited_assignment_even_with_same_affected_client(panel: TestClient) -> None:
    baseline = panel.get("/admin/api/state").json()["revision"]
    draft = {
        "revision": baseline,
        "changes": [{"kind": "client", "id": ROUTER_ID, "data": {"subscriptionInbounds": {DEFAULT_ID: [B_ID]}}}],
    }
    preview = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    assert preview["affected"] == [{"id": ROUTER_ID, "profiles": [DEFAULT_ID]}]
    new_default = (
        _command(
            panel,
            {
                "kind": "settings",
                "revision": baseline,
                "data": {"subscriptionTypes": {DEFAULT_ID: {"inboundIds": [A_ID]}}},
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
        _command(
            panel,
            {
                "kind": "settings",
                "revision": initial["revision"],
                "data": {"subscriptionTypes": {DEFAULT_ID: {"announce": "Live"}}},
            },
        )
        .raise_for_status()
        .json()
    )
    draft = {
        "revision": changed["revision"],
        "changes": [
            {"kind": "restore", "version": initial["revision"]},
            {"kind": "client", "id": ROUTER_ID, "data": {"comment": "After restore"}},
        ],
    }

    preview = panel.post("/admin/api/draft/preview", json=draft).raise_for_status().json()
    assert preview["config"]["subscriptionTypes"][DEFAULT_ID]["announce"] == "Initial"
    assert panel.get("/admin/api/state").json()["config"]["subscriptionTypes"][DEFAULT_ID]["announce"] == "Live"

    saved = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    state = panel.get("/admin/api/state").json()

    assert state["revision"] == saved["revision"] == changed["revision"] + 1
    assert state["config"]["subscriptionTypes"][DEFAULT_ID]["announce"] == "Initial"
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
                "kind": "create-node",
                "id": NODE_ID,
                "data": {"host": "node.example.test", "port": 443, "apiToken": "synthetic-token"},
            },
            {
                "kind": "create-provider",
                "id": FEED_ID,
                "data": {"name": "feed", "url": "https://provider.example.test/private", "updateInterval": 5},
            },
        ],
    }

    class TestNode:
        def __init__(self, node: NodeRecord, *, timeout: float) -> None:
            assert node.id == NODE_ID and node.api_token == "synthetic-token"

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

    node = panel.post("/admin/api/discover/node", json={"id": NODE_ID, "draft": draft}).raise_for_status().json()
    provider = (
        panel.post(
            "/admin/api/discover/provider",
            json={"id": FEED_ID, "selectorKind": "slug", "selector": "entry", "draft": draft},
        )
        .raise_for_status()
        .json()
    )

    assert node["inbounds"] == [{"id": 17, "protocol": "vless", "remark": "Entry"}]
    assert provider == {"entries": [{"slug": "entry", "label": "Entry"}], "match": {"slug": "entry", "label": "Entry"}}
    assert panel.get("/admin/api/state").json()["resolved"] == {}
    assert not (tmp_path / "external_subscriptions.resolved.json").exists()
    assert store.snapshot() == baseline


@pytest.mark.parametrize("path", ["draft/preview", "draft/commit"])
def test_client_creation_requires_stable_identity(panel: TestClient, path: str) -> None:
    baseline = panel.get("/admin/api/state").json()
    operation = {"kind": "create-client", "data": {"comment": "Phone"}}
    result = panel.post(f"/admin/api/{path}", json={"revision": baseline["revision"], "changes": [operation]})
    assert result.status_code == 422
    assert panel.get("/admin/api/state").json() == baseline


@pytest.mark.parametrize("path", ["preview", "changes"])
def test_removed_single_change_routes_cannot_edit_configuration(panel: TestClient, path: str) -> None:
    baseline = panel.get("/admin/api/state").raise_for_status().json()
    response = panel.post(
        f"/admin/api/{path}",
        json={"revision": baseline["revision"], "kind": "client", "id": ROUTER_ID, "data": {"comment": "Changed"}},
    )
    assert response.status_code == 405
    assert panel.get("/admin/api/state").raise_for_status().json() == baseline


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
    snap.raw["subscriptionTypes"][DEFAULT_ID]["announce"] = "changed"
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
            "id": NODE_ID,
            "host": "local.test",
            "port": 443,
            "apiToken": "test-token",
            "inbounds": [{"id": NEW_INBOUND_ID, "label": "Home", "xuiInboundId": 17}],
        }
    ]
    baseline = store.commit(snap.raw, expected_revision=snap.revision.id, actor="Setup", description="Add node")
    staged_attempt = store.publication_attempt

    def publish_concurrently(revision: int) -> int:
        if conflicting_publication:
            published = store.snapshot()
            next(client for client in published.raw["clients"] if client["id"] == ROUTER_ID)["comment"] = "Latest"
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
        _command(
            panel,
            {
                "revision": baseline.id,
                "kind": "client",
                "id": ROUTER_ID,
                "data": {"subscriptionInbounds": {DEFAULT_ID: [NEW_INBOUND_ID]}},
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
        assert latest["config"]["subscriptionTypes"][DEFAULT_ID]["announce"] == "Concurrent notice"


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
        _command(
            panel,
            {
                "revision": baseline.revision.id,
                "kind": "settings",
                "data": {"subscriptionTypes": {DEFAULT_ID: {"announce": "Published"}}},
            },
        )
        .raise_for_status()
        .json()
    )

    assert saved["applicationStatus"] == "partial"
    assert saved["application"][-1]["ok"] is False
    latest = panel.get("/admin/api/state").raise_for_status().json()
    assert latest["revision"] == saved["revision"] == baseline.revision.id + 1
    assert latest["config"]["subscriptionTypes"][DEFAULT_ID]["announce"] == "Published"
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
        return ClientSyncReport(node_results={NODE_ID: healthy} if not previous or not previous.nodes else {})

    monkeypatch.setattr(ClientSyncService, "sync", sync)
    change = {
        "revision": baseline["revision"],
        "kind": "create-node",
        "id": NODE_ID,
        "data": {"host": "local.test", "port": 443, "apiToken": "test-token"},
    }
    saved = _command(panel, change).raise_for_status().json()
    assert saved["applicationStatus"] == "partial"
    assert saved["application"][0]["ok"] is False
    assert _command(panel, change).raise_for_status().json() == saved
    assert len(calls) == 1
    settings = cast(FastAPI, panel.app).state.settings
    with TestClient(create_app(settings, start_telegram=False), base_url="https://testserver") as reopened:
        reopened.cookies.update(panel.cookies)
        assert reopened.get("/admin/api/state").json()["application"]["status"] == "partial"
    assert panel.get("/admin/api/state").json()["application"] == {"status": "partial", "results": saved["application"]}
    metadata = {
        "revision": saved["revision"],
        "kind": "settings",
        "data": {"subscriptionTypes": {DEFAULT_ID: {"announce": "Hello"}}},
    }
    new = _command(panel, metadata).raise_for_status().json()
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
    published = panel.get("/admin/api/state").raise_for_status().json()
    final_label = "Renamed" if delete_renamed else "A"
    changes = [{"kind": "inbound", "id": A_ID, "data": {"label": "Renamed"}}]
    if delete_renamed:
        changes.append({"kind": "delete-inbound", "id": A_ID})
    changes.append(
        {
            "kind": "create-inbound",
            "id": NEW_INBOUND_ID,
            "data": {"label": final_label, "uri": "ss://replacement"},
        }
    )
    draft = {"revision": published["revision"], "changes": changes}
    panel.post("/admin/api/draft/preview", json=draft).raise_for_status()
    panel.post("/admin/api/draft/commit", json=draft).raise_for_status()

    current = panel.get("/admin/api/state").raise_for_status().json()
    by_label = {row["label"]: row["id"] for row in current["config"]["externalInbounds"]}
    assert by_label[final_label] == NEW_INBOUND_ID
    if not delete_renamed:
        assert by_label["Renamed"] == A_ID


@pytest.mark.parametrize("value", ["letters", "0", "-12"])
def test_invalid_telegram_id_fails_before_publication(panel: TestClient, value: str) -> None:
    store = cast(FastAPI, panel.app).state.store
    rev = store.snapshot().revision.id
    draft = {"revision": rev, "changes": [{"kind": "client", "id": ROUTER_ID, "data": {"telegramId": value}}]}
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
            {"kind": "create-inbound", "id": NEW_INBOUND_ID, "data": {"label": "New", "uri": "ss://new"}},
        ],
    }
    initial = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    repeated = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    assert initial["revision"] == repeated["revision"]
    assert store.snapshot().revision.id == initial["revision"]


def test_stale_draft_cannot_edit_recreated_inbound_with_same_label(panel: TestClient) -> None:
    old_id = "41a86073-5bb8-464d-915b-53b792f08361"
    new_id = "8dd19485-0b8c-440d-a3f0-280b6cf7401a"
    data = {"label": "Original", "uri": "ss://synthetic-temporary"}
    baseline = panel.get("/admin/api/state").raise_for_status().json()["revision"]
    published = (
        panel.post(
            "/admin/api/draft/commit",
            json={"revision": baseline, "changes": [{"kind": "create-inbound", "id": old_id, "data": data}]},
        )
        .raise_for_status()
        .json()
    )
    stale = {
        "revision": published["revision"],
        "changes": [{"kind": "inbound", "id": old_id, "data": {"label": "Stale"}}],
    }
    panel.post(
        "/admin/api/draft/commit",
        json={
            "revision": published["revision"],
            "changes": [
                {"kind": "delete-inbound", "id": old_id},
                {"kind": "create-inbound", "id": new_id, "data": data},
            ],
        },
    ).raise_for_status()

    assert panel.post("/admin/api/draft/commit", json=stale).status_code == 409
    assert panel.get("/admin/api/state", params={"screen": "inbound", "inboundId": old_id}).status_code == 404
    current = panel.get("/admin/api/state").raise_for_status().json()
    assert [row for row in current["config"]["externalInbounds"] if row["label"] == "Original"] == [
        {"id": new_id, **data},
    ]


def test_inbound_history_remains_continuous_after_label_rename(panel: TestClient) -> None:
    inbound_id = "41a86073-5bb8-464d-915b-53b792f08361"
    baseline = panel.get("/admin/api/state").raise_for_status().json()["revision"]
    created = (
        panel.post(
            "/admin/api/draft/commit",
            json={
                "revision": baseline,
                "changes": [
                    {
                        "kind": "create-inbound",
                        "id": inbound_id,
                        "data": {"label": "before", "uri": "ss://synthetic-history"},
                    }
                ],
            },
        )
        .raise_for_status()
        .json()["revision"]
    )
    renamed = (
        panel.post(
            "/admin/api/draft/commit",
            json={"revision": created, "changes": [{"kind": "inbound", "id": inbound_id, "data": {"label": "after"}}]},
        )
        .raise_for_status()
        .json()["revision"]
    )

    scope = {"inboundId": inbound_id}
    history = panel.get("/admin/api/history", params=scope).raise_for_status().json()
    assert [item["revision"] for item in history["items"]] == [renamed, created]
    response = panel.get(f"/admin/api/history/{renamed}", params=scope).raise_for_status()
    detail = response.json()
    assert detail["names"] == {inbound_id: "after"}
    assert GUEST_ID not in response.text
    assert "guest" not in response.text
    assert detail["changes"] == [
        {"path": ["externalInbounds", inbound_id, "label"], "before": "before", "after": "after"},
    ]


def test_scoped_restore_resolves_historical_assignments_by_inbound_id(panel: TestClient) -> None:
    inbound_id = "41a86073-5bb8-464d-915b-53b792f08361"
    client_id = "8dd19485-0b8c-440d-a3f0-280b6cf7401a"
    baseline = panel.get("/admin/api/state").raise_for_status().json()
    profile_id = next(iter(baseline["config"]["subscriptionTypes"]))
    assigned = (
        panel.post(
            "/admin/api/draft/commit",
            json={
                "revision": baseline["revision"],
                "changes": [
                    {
                        "kind": "create-inbound",
                        "id": inbound_id,
                        "data": {
                            "label": "before",
                            "uri": "ss://synthetic-restore",
                        },
                    },
                    {
                        "kind": "create-client",
                        "id": client_id,
                        "data": {
                            "comment": "Original",
                            "subscriptionInbounds": {profile_id: [inbound_id]},
                        },
                    },
                ],
            },
        )
        .raise_for_status()
        .json()["revision"]
    )
    changed = (
        panel.post(
            "/admin/api/draft/commit",
            json={
                "revision": assigned,
                "changes": [
                    {"kind": "inbound", "id": inbound_id, "data": {"label": "after"}},
                    {"kind": "client", "id": client_id, "data": {"subscriptionInbounds": {profile_id: []}}},
                ],
            },
        )
        .raise_for_status()
        .json()["revision"]
    )

    panel.post(
        "/admin/api/draft/commit",
        json={"revision": changed, "changes": [{"kind": "restore", "version": assigned, "clientId": client_id}]},
    ).raise_for_status()
    result = panel.get("/admin/api/state").raise_for_status().json()
    assert result["effective"][client_id][profile_id] == [inbound_id]
    assert next(row for row in result["config"]["externalInbounds"] if row["id"] == inbound_id)["label"] == "after"


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("client", {"comment": "Temporary client"}),
        ("inbound", {"label": "Temporary connection", "uri": "ss://synthetic-temporary"}),
        ("node", {"host": "node.example.test", "port": 443, "apiToken": "synthetic-token"}),
        ("provider", {"name": "Temporary feed", "url": "https://feed.example.test", "updateInterval": 10}),
    ],
)
def test_creation_cannot_reuse_published_id_after_deletion(
    panel: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    data: Document,
) -> None:
    async def sync(_service: ClientSyncService, **_kwargs: object) -> ClientSyncReport:
        return ClientSyncReport(node_results={})

    async def fetch_bodies(_service: ExternalSubscriptionService, urls: set[str]) -> dict[str, str | None]:
        return dict.fromkeys(urls)

    monkeypatch.setattr(ClientSyncService, "sync", sync)
    monkeypatch.setattr(ExternalSubscriptionService, "_fetch_bodies", fetch_bodies)
    baseline = panel.get("/admin/api/state").raise_for_status().json()["revision"]
    entity_id = str(uuid4())
    operation = {"kind": f"create-{kind}", "id": entity_id, "data": data}
    draft = {"revision": baseline, "changes": [operation]}
    created = panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json()
    assert panel.post("/admin/api/draft/commit", json=draft).raise_for_status().json() == created
    panel.post(
        "/admin/api/draft/commit",
        json={
            "revision": created["revision"],
            "changes": [{"kind": f"delete-{kind}", "id": entity_id}],
        },
    ).raise_for_status()
    current = panel.get("/admin/api/state").raise_for_status().json()

    for revision in (baseline, current["revision"]):
        attempt = {"revision": revision, "changes": [operation]}
        assert panel.post("/admin/api/draft/preview", json=attempt).status_code == 409
        assert panel.post("/admin/api/draft/commit", json=attempt).status_code == 409

    assert panel.get("/admin/api/state").raise_for_status().json() == current


def test_history_masks_the_panel_email_when_it_can_be_a_legacy_bearer(panel: TestClient) -> None:
    response = panel.get("/admin/api/history/1", params={"clientId": GUEST_ID}).raise_for_status()
    assert response.json()["names"] == {GUEST_ID: GUEST_ID[:8]}
    assert "guest" not in response.text
