from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from vpn_control_plane.data.configuration import RawConfiguration
from vpn_control_plane.data.models import ControlPlaneState

RecordKind = Literal["client", "inbound"]


@dataclass(frozen=True)
class ConfigurationRevision:
    id: int
    created_at: datetime
    actor: str
    description: str
    restored_from: int | None = None


@dataclass(frozen=True)
class ConfigurationSnapshot:
    raw: RawConfiguration
    revision: ConfigurationRevision


def revision_records(state: ControlPlaneState) -> dict[tuple[RecordKind, str], object]:
    records: dict[tuple[RecordKind, str], object] = {("client", c.id): c for c in state.clients}
    for node in state.nodes:
        for entry in node.inbounds:
            records["inbound", entry.tag] = (node.id, entry)
    for external in state.external_inbounds:
        records["inbound", external.tag] = external
    return records
