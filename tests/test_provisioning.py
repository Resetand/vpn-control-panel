from __future__ import annotations

import asyncio
import secrets
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from storage import client_id, inbound_id, node_id, profile_id, seed_store
from vpn_control_plane.data import ControlPlaneStore, NodeRecord
from vpn_control_plane.data import store as store_module
from vpn_control_plane.provisioning import (
    ProvisioningError,
    ProvisioningService,
    build_client_payload,
    compute_node_flow,
)
from vpn_control_plane.sync import ClientSyncService
from vpn_control_plane.xui import XuiClientInfo, XuiInbound

JsonObject = dict[str, Any]
SUBSCRIPTION_ID = "eHh4eHh4eHh4eHh4eHh4eHh4"


def write_json(path: Path, value: object) -> None:
    seed_store(path, cast(dict[str, Any], value))


def prepare_store(
    tmp_path: Path,
    *,
    clients: list[JsonObject] | None = None,
    inbounds: list[JsonObject] | None = None,
    abroad_tags: list[str] | None = None,
) -> ControlPlaneStore:
    state = build_state(clients=clients or [], inbounds=inbounds)
    if abroad_tags is not None:
        state["defaultClientAbroadInboundTags"] = abroad_tags
    write_json(tmp_path / "control-plane.db", state)
    return ControlPlaneStore(tmp_path / "control-plane.db")


def build_state(
    *,
    clients: list[JsonObject],
    inbounds: list[JsonObject] | None = None,
) -> JsonObject:
    raw_inbounds = inbounds or [
        {"label": "One", "nodeId": 1, "xuiInboundId": 1},
        {"label": "External", "uri": "vless://external#External"},
        {"label": "Two", "nodeId": 2, "xuiInboundId": 2},
    ]
    node_inbounds_by_id: dict[int, list[JsonObject]] = {1: [], 2: []}
    external_inbounds: list[JsonObject] = []
    default_tags: list[str] = []
    for index, item in enumerate(raw_inbounds):
        if "uri" in item:
            tag = str(item.get("tag") or f"external-{index}")
            external_inbounds.append({"tag": tag, "label": item["label"], "uri": item["uri"]})
        else:
            tag = str(item.get("tag") or f"node-{item['nodeId']}-{item['xuiInboundId']}-{index}")
            node_inbounds_by_id[int(item["nodeId"])].append(
                {"tag": tag, "label": item["label"], "xuiInboundId": item["xuiInboundId"]}
            )
        default_tags.append(tag)

    return {
        "nodes": [
            {
                "id": 1,
                "host": "node-1.example.test",
                "port": 443,
                "basePath": "/panel/",
                "apiToken": "token-1",
                "inbounds": node_inbounds_by_id[1],
            },
            {
                "id": 2,
                "host": "node-2.example.test",
                "port": 443,
                "basePath": "/panel/",
                "apiToken": "token-2",
                "inbounds": node_inbounds_by_id[2],
            },
        ],
        "externalInbounds": external_inbounds,
        "clients": clients,
        "defaultClientInboundTags": default_tags,
        "subscription": {},
    }


def inbound(inbound_id: int, protocol: str = "vless", *, network: str = "tcp") -> XuiInbound:
    return XuiInbound(
        id=inbound_id,
        protocol=protocol,
        settings={},
        stream_settings={"network": network},
        sniffing={},
        raw={},
    )


class FakeXuiClient:
    """Fake XuiNodeClient that simulates 3x-ui v3.2.0 client-first API."""

    def __init__(
        self,
        node: NodeRecord,
        available_inbounds: list[XuiInbound],
        initial_clients: dict[str, XuiClientInfo] | None = None,
    ) -> None:
        self.node = node
        self._available_inbounds = available_inbounds
        self._clients: dict[str, XuiClientInfo] = dict(initial_clients or {})
        self.add_calls: list[tuple[JsonObject, list[int]]] = []
        self.attach_calls: list[tuple[str, list[int]]] = []
        self.closed = False

    async def list_inbounds(self) -> list[XuiInbound]:
        return self._available_inbounds

    async def get_client(self, email: str) -> XuiClientInfo | None:
        return self._clients.get(email)

    async def list_clients(self) -> list[XuiClientInfo]:
        return list(self._clients.values())

    async def add_client(self, client: JsonObject, inbound_ids: list[int]) -> None:
        self.add_calls.append((client, inbound_ids))
        email = str(client.get("email", ""))
        self._clients[email] = XuiClientInfo(client=client, inbound_ids=list(inbound_ids))

    async def attach_client(self, email: str, inbound_ids: list[int]) -> None:
        self.attach_calls.append((email, inbound_ids))
        existing = self._clients.get(email)
        if existing is not None:
            merged = sorted(set(existing.inbound_ids) | set(inbound_ids))
            self._clients[email] = XuiClientInfo(client=existing.client, inbound_ids=merged)

    async def update_client(self, email: str, client: JsonObject) -> None:
        self._clients[email] = XuiClientInfo(client=client, inbound_ids=self._clients[email].inbound_ids)

    async def close(self) -> None:
        self.closed = True


def service_with_fakes(
    store: ControlPlaneStore,
    inbounds_by_node: dict[int, list[XuiInbound]],
    initial_clients_by_node: dict[int, dict[str, XuiClientInfo]] | None = None,
) -> tuple[ProvisioningService, dict[int, FakeXuiClient]]:
    fake_clients: dict[int, FakeXuiClient] = {}
    initial_clients_by_node = initial_clients_by_node or {}

    fixture_ids = {node_id(number): number for number in inbounds_by_node}

    def factory(node: NodeRecord) -> FakeXuiClient:
        number = fixture_ids[node.id]
        client = fake_clients.get(number)
        if client is None:
            client = FakeXuiClient(node, inbounds_by_node[number], initial_clients_by_node.get(number))
            fake_clients[number] = client
        return client

    service = ProvisioningService(
        store,
        node_client_factory=cast(Any, factory),
        subscription_id_factory=lambda: SUBSCRIPTION_ID,
    )
    return service, fake_clients


def two_panel_store(tmp_path: Path) -> ControlPlaneStore:
    return prepare_store(
        tmp_path,
        clients=[
            {"id": "1001", "subId": "sub-alice", "inboundTags": ["a"]},
            {"id": "1002", "subId": "sub-bob", "inboundTags": ["b"]},
        ],
        inbounds=[
            {"tag": "a", "label": "A", "nodeId": 1, "xuiInboundId": 1},
            {"tag": "b", "label": "B", "nodeId": 2, "xuiInboundId": 2},
        ],
        abroad_tags=[],
    )


@pytest.mark.asyncio
async def test_issuance_to_another_panel_does_not_wait_for_pending_write(tmp_path: Path) -> None:
    store = two_panel_store(tmp_path)
    adding = asyncio.Event()
    resume = asyncio.Event()

    class PausedPanel(FakeXuiClient):
        async def add_client(self, client: JsonObject, inbound_ids: list[int]) -> None:
            adding.set()
            await resume.wait()
            await super().add_client(client, inbound_ids)

    a, b = store.load_nodes()
    panels = {a.id: PausedPanel(a, [inbound(1)]), b.id: FakeXuiClient(b, [inbound(2)])}

    def factory(node: NodeRecord) -> Any:
        return panels[node.id]

    first = ProvisioningService(store, node_client_factory=factory)
    second = ProvisioningService(ControlPlaneStore(store.data_file), node_client_factory=factory)
    pending = asyncio.create_task(first.ensure_telegram_user(1001, comment="Alice"))
    try:
        await asyncio.wait_for(adding.wait(), timeout=5)
        issued = await asyncio.wait_for(second.ensure_telegram_user(1002, comment="Bob"), timeout=1)
        assert issued.created == 1
    finally:
        resume.set()
        await asyncio.wait_for(pending, timeout=5)


@pytest.mark.asyncio
async def test_concurrent_writes_to_the_same_panel_preserve_both_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = prepare_store(tmp_path, inbounds=[{"tag": "a", "label": "A", "nodeId": 1, "xuiInboundId": 1}])
    adding = asyncio.Event()
    resume = asyncio.Event()

    class ReadModifyWritePanel(FakeXuiClient):
        async def add_client(self, client: JsonObject, inbound_ids: list[int]) -> None:
            clients = self._clients.copy()
            if client["email"] == "1001":
                adding.set()
                await resume.wait()
            clients[client["email"]] = XuiClientInfo(client=client, inbound_ids=inbound_ids)
            self._clients = clients

    panel = ReadModifyWritePanel(store.load_nodes()[0], [inbound(1)])
    first = ProvisioningService(store, node_client_factory=lambda _: cast(Any, panel))
    second = ProvisioningService(ControlPlaneStore(store.data_file), node_client_factory=lambda _: cast(Any, panel))
    pending = asyncio.create_task(first.ensure_telegram_user(1001, comment="Alice"))
    try:
        await asyncio.wait_for(adding.wait(), timeout=5)
        monkeypatch.setattr(store_module, "PANEL_LOCK_TIMEOUT", 0.2)
        with pytest.raises(ProvisioningError, match="timed out waiting for panel writes"):
            await asyncio.wait_for(second.ensure_telegram_user(1002, comment="Bob"), timeout=1)
    finally:
        resume.set()
        await asyncio.wait_for(pending, timeout=5)

    issued = await second.ensure_telegram_user(1002, comment="Bob")
    assert issued.created == 1
    assert {client.client["email"] for client in await panel.list_clients()} == {"1001", "1002"}


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "apply"])
async def test_only_writing_sync_blocks_issuance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    store = two_panel_store(tmp_path)
    listing = asyncio.Event()
    resume = asyncio.Event()

    class PausedPanel(FakeXuiClient):
        async def list_clients(self) -> list[XuiClientInfo]:
            listing.set()
            await resume.wait()
            return await super().list_clients()

    a, b = store.load_nodes()
    panels = {a.id: PausedPanel(a, [inbound(1)]), b.id: FakeXuiClient(b, [inbound(2)])}

    def factory(node: NodeRecord) -> Any:
        return panels[node.id]

    sync = ClientSyncService(store, node_client_factory=factory, dry_run=dry_run)
    provisioning = ProvisioningService(ControlPlaneStore(store.data_file), node_client_factory=factory)
    pending = asyncio.create_task(sync.sync())
    try:
        await asyncio.wait_for(listing.wait(), timeout=5)
        monkeypatch.setattr(store_module, "PANEL_LOCK_TIMEOUT", 0.2)
        if dry_run:
            issued = await asyncio.wait_for(provisioning.ensure_telegram_user(1002, comment="Bob"), timeout=1)
            assert issued.created == 1
        else:
            with pytest.raises(ProvisioningError, match="timed out waiting for panel writes"):
                await asyncio.wait_for(provisioning.ensure_telegram_user(1002, comment="Bob"), timeout=1)
    finally:
        resume.set()
        await asyncio.wait_for(pending, timeout=5)


@pytest.mark.asyncio
async def test_new_client_provisioning_adds_to_all_nodes_and_persists_record(tmp_path: Path) -> None:
    store = prepare_store(tmp_path)
    service, clients = service_with_fakes(store, {1: [inbound(1, "vless")], 2: [inbound(2, "vmess")]})

    result = await service.ensure_telegram_user(123, comment="Kirill", username="resetand")

    assert str(UUID(result.client.id)) == result.client.id
    assert result.client.xui_email == "123"
    assert result.client.effective_sub_id == SUBSCRIPTION_ID
    assert result.created == 2
    # Node 1: one add_client call with all target inbound ids
    assert len(clients[1].add_calls) == 1
    payload_1, ids_1 = clients[1].add_calls[0]
    assert payload_1["email"] == "123"
    assert payload_1["subId"] == SUBSCRIPTION_ID
    assert payload_1["tgId"] == 123
    assert payload_1["flow"] == "xtls-rprx-vision"  # vless + tcp
    assert ids_1 == [1]
    # Node 2: vmess gets no flow
    assert len(clients[2].add_calls) == 1
    payload_2, ids_2 = clients[2].add_calls[0]
    assert payload_2["email"] == "123"
    assert payload_2["flow"] == ""  # vmess → no flow
    assert ids_2 == [2]
    saved = store.snapshot().raw
    assert saved["clients"] == [
        {
            "id": result.client.id,
            "xuiEmail": "123",
            "comment": "Kirill (@resetand)",
            "telegramId": "123",
            "subId": SUBSCRIPTION_ID,
        }
    ]


@pytest.mark.asyncio
async def test_returning_client_reuses_existing_inbound_assignments(tmp_path: Path) -> None:
    store = prepare_store(tmp_path, clients=[{"id": "123", "comment": "Existing"}])
    email = "123"
    initial = {
        1: {email: XuiClientInfo(client={"email": email}, inbound_ids=[1])},
        2: {email: XuiClientInfo(client={"email": email}, inbound_ids=[2])},
    }
    service, clients = service_with_fakes(
        store,
        {1: [inbound(1, "vless")], 2: [inbound(2, "trojan")]},
        initial,
    )

    result = await service.ensure_telegram_user(123, comment="New comment")

    assert result.created == 0
    assert result.reused == 2
    assert clients[1].add_calls == []
    assert clients[2].add_calls == []
    assert clients[1].attach_calls == []
    assert clients[2].attach_calls == []
    saved = store.snapshot().raw
    assert saved["clients"] == [
        {
            "id": client_id("123"),
            "xuiEmail": "123",
            "comment": "Existing",
            "telegramId": "123",
            "subId": SUBSCRIPTION_ID,
            "legacySubId": "123",
        }
    ]


@pytest.mark.asyncio
async def test_partial_provisioning_adds_only_missing_cross_node_inbounds(tmp_path: Path) -> None:
    # Node 1 already has the client; node 2 does not.
    store = prepare_store(tmp_path)
    email = "123"
    initial = {1: {email: XuiClientInfo(client={"email": email}, inbound_ids=[1])}}
    service, clients = service_with_fakes(
        store,
        {1: [inbound(1, "vless")], 2: [inbound(2, "trojan")]},
        initial,
    )

    result = await service.ensure_telegram_user(123, comment="Partial")

    assert result.created == 1
    assert result.reused == 1
    assert clients[1].add_calls == []
    assert len(clients[2].add_calls) == 1
    assert clients[2].add_calls[0][0]["email"] == email
    assert clients[2].add_calls[0][0]["subId"] == SUBSCRIPTION_ID


@pytest.mark.asyncio
async def test_partial_provisioning_attaches_missing_inbounds_within_a_node(tmp_path: Path) -> None:
    # One node with two target inbounds; client exists but only on inbound 1.
    store = prepare_store(
        tmp_path,
        inbounds=[
            {"tag": "a", "label": "A", "nodeId": 1, "xuiInboundId": 1},
            {"tag": "b", "label": "B", "nodeId": 1, "xuiInboundId": 2},
        ],
    )
    email = "123"
    initial = {1: {email: XuiClientInfo(client={"email": email}, inbound_ids=[1])}}
    service, clients = service_with_fakes(
        store,
        {1: [inbound(1, "vless"), inbound(2, "vless")]},
        initial,
    )

    result = await service.ensure_telegram_user(123, comment="Attach missing")

    assert result.created == 1
    assert result.reused == 1
    assert clients[1].add_calls == []
    assert len(clients[1].attach_calls) == 1
    assert clients[1].attach_calls[0] == (email, [2])


@pytest.mark.asyncio
async def test_external_inbounds_are_skipped_during_provisioning(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        inbounds=[
            {"label": "External", "uri": "vless://external#External"},
            {"label": "One", "nodeId": 1, "xuiInboundId": 1},
        ],
    )
    service, clients = service_with_fakes(store, {1: [inbound(1, "vless")], 2: []})

    await service.ensure_telegram_user(123, comment="Skip external")

    assert len(clients[1].add_calls) == 1
    assert 2 not in clients


@pytest.mark.asyncio
async def test_explicit_client_inbound_tags_restrict_provisioning_scope(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        clients=[{"id": "123", "comment": "Existing", "inboundTags": ["personal"]}],
        inbounds=[
            {"tag": "default", "label": "Default", "nodeId": 1, "xuiInboundId": 1},
            {"tag": "personal", "label": "Personal", "nodeId": 2, "xuiInboundId": 2},
        ],
        abroad_tags=[],
    )
    service, clients = service_with_fakes(store, {1: [inbound(1, "vless")], 2: [inbound(2, "vless")]})

    result = await service.ensure_telegram_user(123, comment="Keep override")

    assert result.created == 1
    assert 1 not in clients  # node 1 not touched
    assert clients[2].add_calls[0][0]["email"] == "123"
    assert result.client.subscription_inbounds[profile_id("default")] == [inbound_id("personal")]


@pytest.mark.asyncio
async def test_restricted_client_is_provisioned_on_default_inbounds_its_abroad_link_falls_back_to(
    tmp_path: Path,
) -> None:
    store = prepare_store(
        tmp_path,
        clients=[{"id": "123", "comment": "Existing", "inboundTags": ["personal"]}],
        inbounds=[
            {"tag": "default", "label": "Default", "nodeId": 1, "xuiInboundId": 1},
            {"tag": "personal", "label": "Personal", "nodeId": 2, "xuiInboundId": 2},
        ],
    )
    service, clients = service_with_fakes(store, {1: [inbound(1, "vless")], 2: [inbound(2, "vless")]})

    result = await service.ensure_telegram_user(123, comment="Existing")

    assert result.created == 2
    assert clients[1].add_calls[0][1] == [1]
    assert clients[2].add_calls[0][1] == [2]


@pytest.mark.asyncio
async def test_abroad_inbound_tags_are_provisioned_and_kept_on_the_record(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        clients=[{"id": "123", "comment": "Existing", "inboundTags": ["default"], "abroadInboundTags": ["abroad"]}],
        inbounds=[
            {"tag": "default", "label": "Default", "nodeId": 1, "xuiInboundId": 1},
            {"tag": "abroad", "label": "Abroad", "nodeId": 2, "xuiInboundId": 2},
        ],
    )
    service, clients = service_with_fakes(store, {1: [inbound(1, "vless")], 2: [inbound(2, "vless")]})

    result = await service.ensure_telegram_user(123, comment="Existing")

    assert clients[1].add_calls[0][1] == [1]
    assert clients[2].add_calls[0][1] == [2]
    assert result.client.subscription_inbounds[profile_id("abroad")] == [inbound_id("abroad")]
    assert store.load_state().clients[0].subscription_inbounds[profile_id("abroad")] == [inbound_id("abroad")]


@pytest.mark.asyncio
async def test_third_subscription_type_provisions_its_own_inbounds(tmp_path: Path) -> None:
    state = build_state(
        clients=[{"id": "123"}],
        inbounds=[
            {"tag": "home", "label": "Home", "nodeId": 1, "xuiInboundId": 1},
            {"tag": "work", "label": "Work", "nodeId": 2, "xuiInboundId": 2},
        ],
    )
    del state["defaultClientInboundTags"]
    state["subscriptionTypes"] = {
        "default": {"label": "Home", "inboundTags": []},
        "abroad": {"label": "Abroad", "inboundTags": []},
        "work": {"label": "Work", "inboundTags": ["work"]},
    }
    path = tmp_path / "control-plane.db"
    write_json(path, state)
    store = ControlPlaneStore(path)
    service, panels = service_with_fakes(store, {1: [inbound(1)], 2: [inbound(2)]})

    result = await service.ensure_telegram_user(123, comment="Existing")

    assert result.created == 1
    assert 1 not in panels
    assert panels[2].add_calls[0][1] == [2]


def test_vless_flow_applied_when_all_node_targets_are_tcp_vless() -> None:
    tcp_flow = compute_node_flow([inbound(1, "vless", network="tcp")], "custom-flow")
    assert tcp_flow == "custom-flow"


def test_vless_flow_empty_for_non_tcp_or_non_vless_inbounds() -> None:
    ws_flow = compute_node_flow([inbound(1, "vless", network="ws")], "custom-flow")
    vmess_flow = compute_node_flow([inbound(1, "vmess")], "custom-flow")
    assert ws_flow == ""
    assert vmess_flow == ""


def test_vless_flow_empty_when_mixed_tcp_and_non_tcp_vless_on_same_node() -> None:
    mixed_flow = compute_node_flow(
        [
            inbound(1, "vless", network="tcp"),
            inbound(2, "vless", network="ws"),
        ],
        "custom-flow",
    )
    assert mixed_flow == ""


def test_client_payload_contains_required_fields_without_credentials() -> None:
    payload = build_client_payload(
        xui_email="456",
        sub_id="sub-xyz",
        comment="Test user",
        telegram_id=456,
        flow="xtls-rprx-vision",
    )

    assert payload["email"] == "456"
    assert payload["subId"] == "sub-xyz"
    assert payload["comment"] == "Test user"
    assert payload["tgId"] == 456
    assert payload["flow"] == "xtls-rprx-vision"
    assert payload["enable"] is True
    # Server generates credentials — no id/password/auth in payload
    assert "id" not in payload
    assert "password" not in payload
    assert "auth" not in payload


@pytest.mark.asyncio
async def test_concurrent_provisioning_for_same_client_is_serialized(tmp_path: Path) -> None:
    store = prepare_store(tmp_path, inbounds=[{"label": "One", "nodeId": 1, "xuiInboundId": 1}])
    service, clients = service_with_fakes(store, {1: [inbound(1, "vless")]})

    await asyncio.gather(
        service.ensure_telegram_user(123, comment="Concurrent"),
        service.ensure_telegram_user(123, comment="Concurrent"),
    )

    assert len(clients[1].add_calls) == 1


@pytest.mark.asyncio
async def test_provisioning_keeps_admin_changes_saved_while_node_request_was_pending(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        clients=[{"id": "123", "comment": "Original", "telegram_id": "123", "sub_id": None}, {"id": "another"}],
        inbounds=[{"label": "One", "nodeId": 1, "xuiInboundId": 1}],
    )
    request_started = asyncio.Event()
    continue_request = asyncio.Event()

    class PausedNode(FakeXuiClient):
        async def get_client(self, email: str) -> XuiClientInfo | None:
            request_started.set()
            await continue_request.wait()
            return await super().get_client(email)

    node = PausedNode(store.load_nodes()[0], [inbound(1)])
    service = ProvisioningService(
        store, node_client_factory=lambda _: cast(Any, node), subscription_id_factory=lambda: SUBSCRIPTION_ID
    )
    issuing = asyncio.create_task(service.ensure_telegram_user(123, comment="Telegram name"))
    await asyncio.wait_for(request_started.wait(), timeout=5)

    admin_snapshot = store.snapshot()
    draft = admin_snapshot.raw
    draft["clients"][0]["comment"] = "Owner comment"
    draft["clients"].append({"id": client_id("new"), "xuiEmail": "new", "subId": "new-token"})
    draft["subscriptionTypes"][profile_id("default")]["announce"] = "Maintenance"
    store.commit(draft, expected_revision=admin_snapshot.revision.id, actor="Owner", description="Edit")
    continue_request.set()
    issued = await issuing

    assert issued.client.comment == "Owner comment"
    assert issued.client.telegram_id == "123"
    assert issued.client.legacy_subscription_ids == {"123"}
    assert store.snapshot().raw["clients"][0]["subId"] == SUBSCRIPTION_ID
    assert [client.xui_email for client in store.load_state().clients] == ["123", "another", "new"]
    assert store.load_state().subscription_types[profile_id("default")].announce == "Maintenance"
    assert [revision.actor for revision in store.list_revisions()] == ["Owner", "Telegram", "Система"]


@pytest.mark.asyncio
async def test_telegram_issuance_preserves_detached_client_and_reserves_a_new_identity(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        clients=[{"id": "123", "telegramId": "123", "subId": "original-subscription"}],
        inbounds=[{"label": "One", "nodeId": 1, "xuiInboundId": 1}],
    )
    snapshot = store.snapshot()
    snapshot.raw["clients"][0].pop("telegramId")
    store.commit(snapshot.raw, expected_revision=snapshot.revision.id, actor="Owner", description="Unlink")
    service, panels = service_with_fakes(store, {1: [inbound(1)]})

    first, second = await asyncio.gather(
        service.ensure_telegram_user(123, comment="New client"),
        service.ensure_telegram_user(123, comment="New client"),
    )

    assert first.client == second.client
    assert first.client.xui_email != "123"
    assert first.client.telegram_id == "123"
    previous = store.subscription("original-subscription", "default")
    assert previous is not None
    assert previous[1].xui_email == "123"
    assert previous[1].id != first.client.id
    assert previous[1].telegram_id is None
    [(payload, _)] = panels[1].add_calls
    assert payload["email"] == first.client.xui_email
    assert payload["tgId"] == 123


@pytest.mark.asyncio
async def test_repeated_issuance_keeps_subscription_id_and_revision(tmp_path: Path) -> None:
    store = prepare_store(tmp_path, inbounds=[{"label": "One", "nodeId": 1, "xuiInboundId": 1}])
    service, _ = service_with_fakes(store, {1: [inbound(1)]})
    issued = await service.ensure_telegram_user(123, comment="Initial")
    revision = store.snapshot().revision

    repeated = await service.ensure_telegram_user(123, comment="Changed Telegram name")

    assert repeated.client == issued.client
    assert store.snapshot().revision == revision


@pytest.mark.asyncio
async def test_issuance_reconciles_assignments_changed_during_panel_call(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        inbounds=[
            {"tag": "a", "label": "A", "nodeId": 1, "xuiInboundId": 1},
            {"tag": "b", "label": "B", "nodeId": 2, "xuiInboundId": 2},
        ],
    )
    snapshot = store.snapshot()
    draft = snapshot.raw
    draft["subscriptionTypes"][profile_id("default")]["inboundIds"] = [inbound_id("a")]
    draft["subscriptionTypes"][profile_id("abroad")]["inboundIds"] = []
    store.commit(draft, expected_revision=snapshot.revision.id, actor="Owner", description="Select A")
    adding = asyncio.Event()
    resume = asyncio.Event()

    class PausedNode(FakeXuiClient):
        async def add_client(self, client: JsonObject, inbound_ids: list[int]) -> None:
            adding.set()
            await resume.wait()
            await super().add_client(client, inbound_ids)

    a, b = store.load_nodes()
    panels = {a.id: PausedNode(a, [inbound(1)]), b.id: FakeXuiClient(b, [inbound(2)])}
    service = ProvisioningService(store, node_client_factory=lambda node: cast(Any, panels[node.id]))

    issued = asyncio.create_task(service.ensure_telegram_user(123, comment="Fixture"))
    try:
        await asyncio.wait_for(adding.wait(), timeout=5)
        current = store.snapshot()
        current.raw["subscriptionTypes"][profile_id("default")]["inboundIds"] = [inbound_id("b")]
        store.commit(current.raw, expected_revision=current.revision.id, actor="Owner", description="Select B")
    finally:
        resume.set()
    result = await issued

    configured = await panels[b.id].get_client("123")
    assert configured is not None
    assert configured.inbound_ids == [2]
    assert configured.client["subId"] == result.client.effective_sub_id


@pytest.mark.asyncio
async def test_retry_keeps_subscription_identity_after_partial_provisioning(tmp_path: Path) -> None:
    store = prepare_store(tmp_path)
    available = False

    class IntermittentNode(FakeXuiClient):
        async def add_client(self, client: JsonObject, inbound_ids: list[int]) -> None:
            if not available:
                raise ProvisioningError("Panel unavailable")
            await super().add_client(client, inbound_ids)

    a, b = store.load_nodes()
    panels = {a.id: FakeXuiClient(a, [inbound(1)]), b.id: IntermittentNode(b, [inbound(2)])}
    service = ProvisioningService(store, node_client_factory=lambda node: cast(Any, panels[node.id]))
    with pytest.raises(ProvisioningError):
        await service.ensure_telegram_user(123, comment="Fixture")
    partial = await panels[a.id].get_client("123")
    assert partial is not None

    available = True
    restarted = ProvisioningService(store, node_client_factory=lambda node: cast(Any, panels[node.id]))
    result = await restarted.ensure_telegram_user(123, comment="Fixture")
    configured = await panels[b.id].get_client("123")

    assert configured is not None
    assert configured.client["subId"] == partial.client["subId"] == result.client.effective_sub_id


@pytest.mark.asyncio
async def test_manual_issuance_skips_a_reserved_panel_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = prepare_store(tmp_path, clients=[{"id": "taken", "subId": "existing", "inboundTags": []}])
    candidates = iter(["taken", "available"])
    monkeypatch.setattr(secrets, "token_hex", lambda _: next(candidates))
    service, _ = service_with_fakes(store, {1: [inbound(1)], 2: [inbound(2)]})
    result = await service.issue_manual_client(comment="Extra")
    assert result.client.xui_email == "available"
    original = store.client_subscription(client_id("taken"), profile_id("default"))
    assert original is not None
    assert original[1].effective_sub_id == "existing"
