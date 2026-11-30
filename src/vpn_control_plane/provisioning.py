from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from httpx import URL, HTTPError

from vpn_control_plane.data import (
    ClientRecord,
    ControlPlaneState,
    ControlPlaneStore,
    ExternalCatalogInbound,
    NodeCatalogInbound,
    NodeRecord,
    provisioned_inbound_ids,
)
from vpn_control_plane.data.store import PanelWriteTimeout
from vpn_control_plane.xui import XuiClientInfo, XuiError, XuiInbound, XuiNodeClient, XuiNodeEndpoint


class ProvisioningError(RuntimeError):
    pass


JsonObject = dict[str, Any]
SUBSCRIPTION_ID_BYTES = 18
MAX_PROVISIONING_ATTEMPTS = 3
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProvisioningResult:
    client: ClientRecord
    created: int
    reused: int


def effective_telegram_id(record: ClientRecord) -> int | None:
    return int(record.telegram_id) if record.telegram_id is not None else None


def compute_node_flow(inbounds: list[XuiInbound], default_vless_flow: str) -> str:
    """Return default_vless_flow when all vless inbounds on this node use TCP; otherwise ""."""
    vless_inbounds = [ib for ib in inbounds if ib.protocol.lower() == "vless"]
    if not vless_inbounds:
        return ""
    if all(str(ib.stream_settings.get("network") or "tcp") == "tcp" for ib in vless_inbounds):
        return default_vless_flow
    return ""


def build_client_payload(
    *,
    xui_email: str,
    sub_id: str,
    comment: str,
    telegram_id: int | None,
    flow: str,
) -> JsonObject:
    payload: JsonObject = {
        "email": xui_email,
        "subId": sub_id,
        "comment": comment,
        "enable": True,
        "limitIp": 0,
        "totalGB": 0,
        "expiryTime": 0,
        "reset": 0,
        "flow": flow,
    }
    if telegram_id is not None:
        payload["tgId"] = telegram_id
    return payload


def generate_subscription_id() -> str:
    return secrets.token_urlsafe(SUBSCRIPTION_ID_BYTES)


def node_connection(node: NodeRecord) -> tuple[XuiNodeEndpoint, str]:
    return XuiNodeEndpoint.from_node(node), node.api_token


def client_panel_fields(record: ClientRecord) -> tuple[str, str, str, int | None]:
    return record.xui_email, record.effective_sub_id, record.comment, effective_telegram_id(record)


def client_node_targets(
    state: ControlPlaneState,
    record: ClientRecord,
    catalog: dict[str, NodeCatalogInbound | ExternalCatalogInbound],
) -> list[tuple[NodeRecord, list[int]]]:
    targets: dict[str, tuple[NodeRecord, dict[int, None]]] = {}
    for inbound_id in provisioned_inbound_ids(state, record):
        entry = catalog[inbound_id]
        if isinstance(entry, NodeCatalogInbound):
            _, ids = targets.setdefault(entry.node.id, (entry.node, {}))
            ids[entry.inbound.xui_inbound_id] = None
    return [(node, list(ids)) for node, ids in targets.values()]


def _target_signature(
    targets: list[tuple[NodeRecord, list[int]]],
) -> dict[str, tuple[tuple[XuiNodeEndpoint, str], frozenset[int]]]:
    return {node.id: (node_connection(node), frozenset(ids)) for node, ids in targets}


@dataclass(frozen=True)
class ClientReconciliation:
    created: bool = False
    updated: bool = False
    attached: int = 0


async def reconcile_panel_client(
    client: XuiNodeClient,
    record: ClientRecord,
    target_ids: list[int],
    inbounds_by_id: dict[int, XuiInbound],
    existing: XuiClientInfo | None,
    *,
    default_vless_flow: str,
    dry_run: bool = False,
) -> ClientReconciliation:
    missing_inbounds = [inbound_id for inbound_id in target_ids if inbound_id not in inbounds_by_id]
    if missing_inbounds:
        raise ProvisioningError(f"inbound(s) {missing_inbounds} not found")

    email, sub_id, comment, telegram_id = client_panel_fields(record)
    if existing is None:
        flow = compute_node_flow([inbounds_by_id[i] for i in target_ids], default_vless_flow)
        payload = build_client_payload(
            xui_email=email, sub_id=sub_id, comment=comment, telegram_id=telegram_id, flow=flow
        )
        if dry_run:
            logger.info("[dry-run] create client %s on inbounds %s", email, target_ids)
            return ClientReconciliation(created=True)
        try:
            await client.add_client(payload, target_ids)
        except (XuiError, HTTPError):
            # A concurrent sync or an unacknowledged request may already have created it.
            existing = await client.get_client(email)
            if existing is None:
                raise
        else:
            return ClientReconciliation(created=True)

    updated = (
        str(existing.client.get("comment") or "") != comment
        or str(existing.client.get("subId") or "") != sub_id
        or (telegram_id is not None and _as_int(existing.client.get("tgId")) != telegram_id)
    )
    if updated:
        payload = {**existing.client, "comment": comment, "subId": sub_id}
        if telegram_id is not None:
            payload["tgId"] = telegram_id
        if dry_run:
            logger.info("[dry-run] update client %s", email)
        else:
            await client.update_client(email, payload)

    attached = set(existing.inbound_ids)
    missing = [inbound_id for inbound_id in target_ids if inbound_id not in attached]
    if missing:
        if dry_run:
            logger.info("[dry-run] attach client %s to inbounds %s", email, missing)
        else:
            await client.attach_client(email, missing)
    return ClientReconciliation(updated=updated, attached=len(missing))


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().removeprefix("-").isdecimal():
        return int(value)
    return None


class ProvisioningService:
    def __init__(
        self,
        store: ControlPlaneStore,
        *,
        default_vless_flow: str = "xtls-rprx-vision",
        node_client_factory: Callable[[NodeRecord], XuiNodeClient] | None = None,
        subscription_id_factory: Callable[[], str] = generate_subscription_id,
    ) -> None:
        self._store = store
        self._default_vless_flow = default_vless_flow.strip()
        self._node_client_factory = node_client_factory or XuiNodeClient
        self._subscription_id_factory = subscription_id_factory

    async def ensure_telegram_user(
        self,
        telegram_user_id: int | str,
        *,
        comment: str,
        username: str | None = None,
    ) -> ProvisioningResult:
        display_comment = f"{comment} (@{username})" if username else comment
        return await self._issue(display_comment, str(telegram_user_id))

    async def issue_manual_client(self, *, comment: str) -> ProvisioningResult:
        return await self._issue(comment, None)

    async def _issue(self, comment: str, telegram_id: str | None) -> ProvisioningResult:
        reserved = await asyncio.to_thread(
            self._store.reserve_client,
            comment=comment,
            telegram_id=telegram_id,
            generate_token=self._subscription_id_factory,
        )
        return await self._apply_reserved_client(reserved)

    async def _apply_reserved_client(self, reserved: ClientRecord) -> ProvisioningResult:
        try:
            async with self._store.client_panel_writes(reserved.xui_email):
                return await self._reconcile_client(reserved)
        except PanelWriteTimeout as exc:
            raise ProvisioningError(str(exc)) from exc

    async def _reconcile_client(self, reserved: ClientRecord) -> ProvisioningResult:
        record, targets = await self._current_targets(reserved)
        for _ in range(MAX_PROVISIONING_ATTEMPTS):
            created = reused = 0
            error: ProvisioningError | XuiError | HTTPError | None = None
            try:
                for node, ids in targets:
                    changed = await self._reconcile_node(node, record, ids)
                    added = len(ids) if changed.created else changed.attached
                    created += added
                    reused += len(ids) - added
            except (ProvisioningError, XuiError, HTTPError) as exc:
                error = exc

            current, current_targets = await self._current_targets(reserved)
            if client_panel_fields(record) == client_panel_fields(current) and (
                _target_signature(targets) == _target_signature(current_targets)
            ):
                if error is not None:
                    raise ProvisioningError("could not configure the required panel inbounds") from error
                return ProvisioningResult(client=current, created=created, reused=reused)
            record, targets = current, current_targets
        raise ProvisioningError("client assignments changed repeatedly during provisioning")

    async def _current_targets(self, reserved: ClientRecord) -> tuple[ClientRecord, list[tuple[NodeRecord, list[int]]]]:
        found = await asyncio.to_thread(self._store.client_targets, reserved.id)
        if found is None or found[0].effective_sub_id != reserved.effective_sub_id:
            raise ProvisioningError(f"client {reserved.id} was removed or its subscription identity changed")
        return found

    async def _reconcile_node(self, node: NodeRecord, record: ClientRecord, ids: list[int]) -> ClientReconciliation:
        client = self._node_client_factory(node)
        try:
            listed = {inbound.id: inbound for inbound in await client.list_inbounds()}
            endpoint = str(URL(XuiNodeEndpoint.from_node(node).base_url))
            async with self._store.node_panel_writes(endpoint):
                existing = await client.get_client(record.xui_email)
                return await reconcile_panel_client(
                    client, record, ids, listed, existing, default_vless_flow=self._default_vless_flow
                )
        finally:
            await client.close()
