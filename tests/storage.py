from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vpn_control_plane.data.legacy import normalize_legacy_configuration
from vpn_control_plane.data.legacy_identity import legacy_entity_id
from vpn_control_plane.data.revisions import ConfigurationRevision
from vpn_control_plane.data.store import ControlPlaneStore


def seed_store(path: Path, raw: dict[str, Any], *, token_salt: str | None = None) -> ControlPlaneStore:
    """Create a real SQLite fixture from an existing configuration example."""
    state = normalize_legacy_configuration(raw, token_salt=token_salt)
    return seed_configuration(path, state, token_salt=token_salt)


def seed_configuration(path: Path, state: dict[str, Any], *, token_salt: str | None = None) -> ControlPlaneStore:
    store = ControlPlaneStore(path, token_salt=token_salt)
    if not path.exists():
        store.import_revision(state, ConfigurationRevision(1, datetime.now(UTC), "Система", "Исходная конфигурация"))
    else:
        store.restore(state)
    return store


def node_id(number: int) -> str:
    return legacy_entity_id("node", str(number))


def inbound_id(tag: str) -> str:
    return legacy_entity_id("inbound", tag)


def profile_id(code: str) -> str:
    return legacy_entity_id("subscription", code)


def client_id(email: str) -> str:
    return legacy_entity_id("client", email)
