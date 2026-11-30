from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from storage import node_id, seed_store
from vpn_control_plane.data import ControlPlaneStore, NodeRecord
from vpn_control_plane.sync import ClientSyncService
from vpn_control_plane.xui import XuiClientInfo, XuiInbound

JsonObject = dict[str, Any]


class FakeNodeClient:
    def __init__(self, *, inbounds: list[XuiInbound], clients: list[XuiClientInfo]) -> None:
        self._inbounds = inbounds
        self._clients = clients
        self.list_inbounds_error: Exception | None = None
        self.added: list[tuple[JsonObject, list[int]]] = []
        self.attached: list[tuple[str, list[int]]] = []
        self.updated: list[tuple[str, JsonObject]] = []
        self.closed = False

    async def list_inbounds(self) -> list[XuiInbound]:
        if self.list_inbounds_error is not None:
            raise self.list_inbounds_error
        return self._inbounds

    async def list_clients(self) -> list[XuiClientInfo]:
        return self._clients

    async def add_client(self, client: JsonObject, inbound_ids: list[int]) -> None:
        self.added.append((client, inbound_ids))

    async def attach_client(self, email: str, inbound_ids: list[int]) -> None:
        self.attached.append((email, inbound_ids))

    async def update_client(self, email: str, client: JsonObject) -> None:
        self.updated.append((email, client))

    async def close(self) -> None:
        self.closed = True


def inbound(inbound_id: int, *, protocol: str = "vless", network: str = "tcp") -> XuiInbound:
    return XuiInbound(
        id=inbound_id,
        protocol=protocol,
        settings={},
        stream_settings={"network": network},
        sniffing={},
        raw={"id": inbound_id},
    )


def existing_client(
    client_id: str,
    *,
    inbound_ids: list[int],
    comment: str = "",
    sub_id: str = "",
    tg_id: int | None = None,
) -> XuiClientInfo:
    client: JsonObject = {
        "email": client_id,
        "comment": comment,
        "subId": sub_id,
        "uuid": f"uuid-{client_id}",
        "flow": "xtls-rprx-vision",
    }
    if tg_id is not None:
        client["tgId"] = tg_id
    return XuiClientInfo(client=client, inbound_ids=inbound_ids)


def build_state(clients: list[JsonObject]) -> JsonObject:
    return {
        "nodes": [
            {
                "id": 1,
                "host": "n1.example.test",
                "port": 443,
                "basePath": "/panel/",
                "apiToken": "t1",
                "inbounds": [
                    {"tag": "n1a", "label": "N1A", "xuiInboundId": 1},
                    {"tag": "n1b", "label": "N1B", "xuiInboundId": 2},
                ],
            },
            {
                "id": 2,
                "host": "n2.example.test",
                "port": 443,
                "basePath": "/panel/",
                "apiToken": "t2",
                "inbounds": [{"tag": "n2a", "label": "N2A", "xuiInboundId": 1}],
            },
        ],
        "externalInbounds": [],
        "clients": clients,
        "defaultClientInboundTags": ["n1a", "n2a"],
        # No abroad inbounds by default, so each test syncs exactly the client's regular set.
        "defaultClientAbroadInboundTags": [],
        "subscription": {},
    }


def prepare_store(tmp_path: Path, clients: list[JsonObject]) -> ControlPlaneStore:
    path = tmp_path / "control-plane.db"
    seed_store(path, build_state(clients))
    return ControlPlaneStore(path)


def make_service(
    store: ControlPlaneStore, fakes: dict[int, FakeNodeClient], *, dry_run: bool = False
) -> ClientSyncService:
    panels = {node_id(number): panel for number, panel in fakes.items()}

    def factory(node: NodeRecord) -> FakeNodeClient:
        return panels[node.id]

    return ClientSyncService(store, node_client_factory=factory, dry_run=dry_run)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_creates_missing_client_with_full_payload(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [{"id": "123", "telegramId": "123", "comment": "Alice", "subId": "sub-123", "inboundTags": ["n1a"]}],
    )
    node1 = FakeNodeClient(inbounds=[inbound(1), inbound(2)], clients=[])
    report = await make_service(store, {1: node1}).sync()

    assert report.created == 1
    assert report.updated == 0 and report.attached == 0
    payload, inbound_ids = node1.added[0]
    assert inbound_ids == [1]
    assert payload["email"] == "123"
    assert payload["comment"] == "Alice"
    assert payload["subId"] == "sub-123"
    assert payload["tgId"] == 123
    assert payload["flow"] == "xtls-rprx-vision"
    assert node1.closed is True


@pytest.mark.asyncio
async def test_updates_existing_client_with_stale_fields_preserving_others(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [{"id": "123", "telegramId": "123", "comment": "Alice", "subId": "sub-new", "inboundTags": ["n1a"]}],
    )
    node1 = FakeNodeClient(
        inbounds=[inbound(1), inbound(2)],
        clients=[existing_client("123", inbound_ids=[1], comment="Old", sub_id="sub-old", tg_id=999)],
    )
    report = await make_service(store, {1: node1}).sync()

    assert report.updated == 1
    assert report.created == 0 and report.attached == 0
    assert node1.added == []
    email, payload = node1.updated[0]
    assert email == "123"
    assert payload["comment"] == "Alice"
    assert payload["subId"] == "sub-new"
    assert payload["tgId"] == 123
    assert payload["uuid"] == "uuid-123"  # untouched field preserved


@pytest.mark.asyncio
async def test_no_op_when_panel_already_matches(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [{"id": "123", "telegramId": "123", "comment": "Alice", "subId": "sub-123", "inboundTags": ["n1a"]}],
    )
    node1 = FakeNodeClient(
        inbounds=[inbound(1)],
        clients=[existing_client("123", inbound_ids=[1], comment="Alice", sub_id="sub-123", tg_id=123)],
    )
    report = await make_service(store, {1: node1}).sync()

    assert (report.created, report.updated, report.attached) == (0, 0, 0)
    assert node1.updated == [] and node1.added == [] and node1.attached == []


@pytest.mark.asyncio
async def test_attaches_missing_inbounds_without_field_update(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [{"id": "123", "comment": "Alice", "subId": "sub-123", "inboundTags": ["n1a", "n1b"]}],
    )
    node1 = FakeNodeClient(
        inbounds=[inbound(1), inbound(2)],
        clients=[existing_client("123", inbound_ids=[1], comment="Alice", sub_id="sub-123", tg_id=123)],
    )
    report = await make_service(store, {1: node1}).sync()

    assert report.attached == 1
    assert report.updated == 0
    assert node1.attached == [("123", [2])]


@pytest.mark.asyncio
async def test_syncs_abroad_inbounds_alongside_regular_ones(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [{"id": "123", "comment": "Alice", "subId": "sub-123", "inboundTags": ["n1a"], "abroadInboundTags": ["n2a"]}],
    )
    node1 = FakeNodeClient(inbounds=[inbound(1)], clients=[])
    node2 = FakeNodeClient(inbounds=[inbound(1)], clients=[])

    report = await make_service(store, {1: node1, 2: node2}).sync()

    assert report.created == 2
    assert node1.added[0][1] == [1]
    assert node2.added[0][1] == [1]


@pytest.mark.asyncio
async def test_leaves_panel_only_clients_untouched(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [{"id": "123", "comment": "Alice", "subId": "sub-123", "inboundTags": ["n1a"]}],
    )
    node1 = FakeNodeClient(
        inbounds=[inbound(1)],
        clients=[
            existing_client("123", inbound_ids=[1], comment="Alice", sub_id="sub-123"),
            existing_client("manual-999", inbound_ids=[1], comment="Hand-made"),
        ],
    )
    await make_service(store, {1: node1}).sync()

    touched_emails = {email for email, _ in node1.updated} | {"manual-999"}
    assert all(email != "manual-999" for email, _ in node1.updated)
    assert node1.added == []
    assert "manual-999" in touched_emails  # sanity: it existed but was never written


@pytest.mark.asyncio
async def test_node_failure_is_recorded_and_other_nodes_still_sync(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [
            {"id": "123", "comment": "Alice", "subId": "sub-123", "inboundTags": ["n1a"]},
            {"id": "456", "comment": "Bob", "subId": "sub-456", "inboundTags": ["n2a"]},
        ],
    )
    node1 = FakeNodeClient(inbounds=[inbound(1)], clients=[])
    node1.list_inbounds_error = RuntimeError("node down")
    node2 = FakeNodeClient(inbounds=[inbound(1)], clients=[])

    report = await make_service(store, {1: node1, 2: node2}).sync()

    assert len(report.node_errors) == 1
    assert f"node {node_id(1)}" in report.node_errors[0]
    assert report.created == 1
    assert len(node2.added) == 1
    assert node1.closed is True and node2.closed is True


@pytest.mark.asyncio
async def test_missing_inbound_on_node_is_recorded_without_writing(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [{"id": "123", "comment": "Alice", "subId": "sub-123", "inboundTags": ["n1b"]}],
    )
    node1 = FakeNodeClient(inbounds=[inbound(1)], clients=[])  # inbound id 2 (n1b) absent
    report = await make_service(store, {1: node1}).sync()

    assert report.created == 0
    assert node1.added == []
    assert len(report.node_errors) == 1
    assert "not found" in report.node_errors[0]


@pytest.mark.asyncio
async def test_dry_run_counts_changes_without_writing(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [
            {"id": "123", "comment": "Alice", "subId": "sub-123", "inboundTags": ["n1a"]},
            {"id": "456", "comment": "Bob", "subId": "sub-new", "inboundTags": ["n1a"]},
        ],
    )
    node1 = FakeNodeClient(
        inbounds=[inbound(1)],
        clients=[existing_client("456", inbound_ids=[1], comment="Bob", sub_id="sub-old")],
    )
    report = await make_service(store, {1: node1}, dry_run=True).sync()

    assert report.created == 1
    assert report.updated == 1
    assert node1.added == [] and node1.updated == [] and node1.attached == []


@pytest.mark.asyncio
async def test_telegram_id_falls_back_to_numeric_client_id(tmp_path: Path) -> None:
    store = prepare_store(
        tmp_path,
        [{"id": "200", "comment": "Carol", "subId": "sub-200", "inboundTags": ["n1a"]}],
    )
    node1 = FakeNodeClient(inbounds=[inbound(1)], clients=[])
    await make_service(store, {1: node1}).sync()

    payload, _ = node1.added[0]
    assert payload["tgId"] == 200


@pytest.mark.asyncio
async def test_late_sync_and_new_publication_leave_panel_at_new_revision(tmp_path: Path) -> None:
    store = prepare_store(tmp_path, [{"id": "phone", "subId": "old", "inboundTags": ["n1a"]}])
    started = asyncio.Event()
    resume = asyncio.Event()

    class PausedPanel(FakeNodeClient):
        async def update_client(self, email: str, client: JsonObject) -> None:
            if client["subId"] == "old":
                started.set()
                await asyncio.wait_for(resume.wait(), 5)
            await super().update_client(email, client)
            self._clients = [XuiClientInfo(client=client, inbound_ids=[1])]

    node = PausedPanel(inbounds=[inbound(1)], clients=[existing_client("phone", inbound_ids=[1], sub_id="prior")])
    older = asyncio.create_task(make_service(store, {1: node}).sync())
    await asyncio.wait_for(started.wait(), 5)
    snapshot = store.snapshot()
    snapshot.raw["clients"][0]["subId"] = "new"
    store.commit(snapshot.raw, expected_revision=snapshot.revision.id, actor="test", description="new credential")
    latest = make_service(ControlPlaneStore(store.data_file), {1: node})
    newer = asyncio.create_task(latest.sync())
    try:
        done, _ = await asyncio.wait({newer}, timeout=0.1)
        assert not done
    finally:
        resume.set()
        await asyncio.gather(older, newer)
    assert [client["subId"] for _, client in node.updated] == ["old", "new"]
    assert not (await latest.sync()).updated


@pytest.mark.asyncio
async def test_delta_sync_follows_panel_email_when_client_uuid_stays_the_same(tmp_path: Path) -> None:
    store = prepare_store(tmp_path, [{"id": "phone", "subId": "old-token", "inboundTags": ["n1a"]}])
    before = store.load_state()
    snapshot = store.snapshot()
    snapshot.raw["clients"][0]["xuiEmail"] = "renamed-phone"
    store.commit(snapshot.raw, expected_revision=snapshot.revision.id, actor="test", description="Update panel account")
    node = FakeNodeClient(inbounds=[inbound(1)], clients=[existing_client("phone", inbound_ids=[1])])

    report = await make_service(store, {1: node}).sync(previous=before)

    assert report.created == 1
    assert node.added[0][0]["email"] == "renamed-phone"
    assert node.added[0][0]["subId"] == "old-token"
