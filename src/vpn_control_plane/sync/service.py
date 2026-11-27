from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from vpn_control_plane.data import (
    ClientRecord,
    ControlPlaneState,
    ControlPlaneStore,
    NodeRecord,
    build_inbound_catalog,
)
from vpn_control_plane.provisioning import (
    client_email,
    client_node_targets,
    client_panel_fields,
    node_connection,
    reconcile_panel_client,
)
from vpn_control_plane.xui import XuiNodeClient

logger = logging.getLogger(__name__)


@dataclass
class ClientSyncReport:
    created: int = 0
    updated: int = 0
    attached: int = 0
    node_errors: list[str] = field(default_factory=list)
    node_results: dict[int, bool] = field(default_factory=dict)

    @property
    def summary(self) -> str:
        line = f"sync: created={self.created}, updated={self.updated}, attached={self.attached}"
        if self.node_errors:
            line += f", node_errors={len(self.node_errors)}"
            for error in self.node_errors:
                line += f"\n  - {error}"
        return line


@dataclass
class _NodePlan:
    node: NodeRecord
    targets: list[tuple[ClientRecord, list[int]]]


class ClientSyncService:
    """Push ``data.json`` clients onto the 3x-ui nodes.

    For every client, ensure it exists on each node that hosts one of its inbounds with
    the ``comment``/``subId``/``tgId`` recorded in ``data.json``; create missing clients
    and attach missing inbounds. Clients present on a panel but absent from ``data.json``
    are never touched, and nothing is ever deleted.
    """

    def __init__(
        self,
        store: ControlPlaneStore,
        *,
        default_vless_flow: str = "xtls-rprx-vision",
        node_client_factory: Callable[[NodeRecord], XuiNodeClient] | None = None,
        dry_run: bool = False,
    ) -> None:
        self._store = store
        self._default_vless_flow = default_vless_flow.strip()
        self._node_client_factory = node_client_factory or XuiNodeClient
        self._dry_run = dry_run

    async def sync(
        self,
        *,
        previous: ControlPlaneState | None = None,
        current: ControlPlaneState | None = None,
    ) -> ClientSyncReport:
        state = current if current is not None else await asyncio.to_thread(self._store.load_state)
        report = ClientSyncReport()
        old_plans = {plan.node.id: plan for plan in self._build_node_plans(previous)} if previous is not None else {}
        for plan in self._build_node_plans(state):
            prior = old_plans.get(plan.node.id)
            if prior and node_connection(prior.node) == node_connection(plan.node):
                old = {c.id: (client_panel_fields(c), set(ids)) for c, ids in prior.targets}
                plan.targets = [
                    (c, ids) for c, ids in plan.targets if old.get(c.id) != (client_panel_fields(c), set(ids))
                ]
            if plan.targets:
                errors = len(report.node_errors)
                await self._sync_node(plan, report)
                report.node_results[plan.node.id] = len(report.node_errors) == errors
        return report

    def _build_node_plans(self, state: ControlPlaneState) -> list[_NodePlan]:
        catalog = build_inbound_catalog(state)
        plans: dict[int, _NodePlan] = {}
        for client in state.clients:
            for node, inbound_ids in client_node_targets(state, client, catalog):
                plan = plans.setdefault(node.id, _NodePlan(node=node, targets=[]))
                plan.targets.append((client, inbound_ids))
        return list(plans.values())

    async def _sync_node(self, plan: _NodePlan, report: ClientSyncReport) -> None:
        client = self._node_client_factory(plan.node)
        try:
            try:
                inbounds_by_id = {ib.id: ib for ib in await client.list_inbounds()}
                existing = {info.client["email"]: info for info in await client.list_clients()}
            except Exception as exc:  # noqa: BLE001 - one dead node must not abort the whole sync.
                logger.warning("Sync skipped node %s: %s", plan.node.id, exc)
                report.node_errors.append(f"node {plan.node.id}: {exc}")
                return
            for record, target_ids in plan.targets:
                try:
                    result = await reconcile_panel_client(
                        client,
                        record,
                        target_ids,
                        inbounds_by_id,
                        existing.get(client_email(record.id)),
                        default_vless_flow=self._default_vless_flow,
                        dry_run=self._dry_run,
                    )
                except Exception as exc:  # noqa: BLE001 - one bad client must not abort the rest.
                    logger.warning("Sync failed for client %s on node %s: %s", record.id, plan.node.id, exc)
                    report.node_errors.append(f"node {plan.node.id}: client {record.id}: {exc}")
                else:
                    report.created += result.created
                    report.updated += result.updated
                    report.attached += result.attached
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                await close()
