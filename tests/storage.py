from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vpn_control_plane.data.legacy import normalize_legacy_configuration
from vpn_control_plane.data.store import ConfigurationRevision, ControlPlaneStore


def seed_store(path: Path, raw: dict[str, Any], *, token_salt: str | None = None) -> ControlPlaneStore:
    """Create a real SQLite fixture from an existing configuration example."""
    store = ControlPlaneStore(path, token_salt=token_salt)
    state = normalize_legacy_configuration(raw, token_salt=token_salt)
    if not path.exists():
        store.import_revision(state, ConfigurationRevision(1, datetime.now(UTC), "Система", "Исходная конфигурация"))
    else:
        store.restore(state)
    return store
