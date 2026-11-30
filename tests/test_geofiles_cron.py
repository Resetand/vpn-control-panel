from __future__ import annotations

from pathlib import Path

import pytest

from storage import node_id, seed_store
from vpn_control_plane.crons.geofiles import update_geofiles_on_all_nodes
from vpn_control_plane.data import ControlPlaneStore, NodeRecord


def write_state(tmp_path: Path, nodes: list[dict[str, object]]) -> None:
    seed_store(tmp_path / "control-plane.db", {"nodes": nodes})


@pytest.mark.asyncio
async def test_update_geofiles_on_all_nodes_continues_after_node_failure(tmp_path: Path) -> None:
    write_state(
        tmp_path,
        [
            {"id": 1, "host": "one.example.test", "port": 443, "apiToken": "token-1"},
            {"id": 2, "host": "two.example.test", "port": 443, "apiToken": "token-2"},
        ],
    )
    updated: list[str] = []
    closed: list[str] = []

    class FakeClient:
        def __init__(self, node: NodeRecord) -> None:
            self.node = node

        async def update_geofiles(self) -> None:
            updated.append(self.node.id)
            if self.node.id == node_id(1):
                raise RuntimeError("temporary node failure")

        async def close(self) -> None:
            closed.append(self.node.id)

    await update_geofiles_on_all_nodes(ControlPlaneStore(tmp_path / "control-plane.db"), client_factory=FakeClient)

    assert updated == [node_id(1), node_id(2)]
    assert closed == [node_id(1), node_id(2)]
