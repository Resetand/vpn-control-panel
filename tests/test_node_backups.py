from __future__ import annotations

from typing import Any, cast

import pytest

from storage import node_id
from vpn_control_plane.backup import collect_node_backup_files
from vpn_control_plane.data import NodeRecord


def node(number: int, host: str) -> NodeRecord:
    return NodeRecord.model_validate(
        {
            "id": node_id(number),
            "host": host,
            "port": 2053,
            "basePath": "panel",
            "apiToken": "token",
        }
    )


class FakeXuiNodeClient:
    def __init__(self, node_record: NodeRecord) -> None:
        self.node = node_record

    async def get_database_backup(self) -> bytes:
        if self.node.id == node_id(2):
            raise RuntimeError("node is down")
        return f"db-{self.node.id}".encode()

    async def get_config_json_backup(self) -> bytes:
        return f"config-{self.node.id}".encode()

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_collects_database_and_config_from_available_nodes_and_reports_errors() -> None:
    files = await collect_node_backup_files(
        [node(1, "eu.example.test"), node(2, "msk.example.test")],
        node_client_factory=cast(Any, FakeXuiNodeClient),
    )

    assert dict(files) == {
        f"eu.example.test-{node_id(1)}-x-ui.db": f"db-{node_id(1)}".encode(),
        f"eu.example.test-{node_id(1)}-xray-config.json": f"config-{node_id(1)}".encode(),
        "node-backup-errors.txt": f"node {node_id(2)} (msk.example.test): node is down\n".encode(),
    }
