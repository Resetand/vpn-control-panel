from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from vpn_control_plane.data.configuration import RawConfiguration
from vpn_control_plane.data.models import ControlPlaneState

RecordKind = Literal["client", "inbound", "node", "provider", "subscription"]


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
    records: dict[tuple[RecordKind, str], object] = {("client", client.id): client for client in state.clients}
    for node in state.nodes:
        records["node", node.id] = node.model_copy(update={"inbounds": []})
        for entry in node.inbounds:
            records["inbound", entry.id] = (node.id, entry)
    for external in state.external_inbounds:
        records["inbound", external.id] = (None, external)
    for provider in state.external_subscriptions:
        records["provider", provider.id] = provider
    for profile_id, profile in state.subscription_types.items():
        records["subscription", profile_id] = profile
    return records
