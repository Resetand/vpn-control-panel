from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from vpn_control_plane.config import Settings
from vpn_control_plane.data.store import ControlPlaneStore
from vpn_control_plane.external_subscriptions.service import ExternalSubscriptionService


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Fetch external subscriptions and update their SQLite cache.")
    parser.add_argument("--data-file", type=Path, default=None, help="Override the SQLite database from settings.")
    args = parser.parse_args()

    settings = Settings()
    store = ControlPlaneStore.from_settings(settings, path=args.data_file)
    store.verify_ready()

    service = ExternalSubscriptionService(store)
    resolved = asyncio.run(service.refresh_all())

    print(f"Resolved inbounds cached in {store.data_file}")
    for source in store.load_feeds():
        if source.id in resolved:
            print(f"  {source.name}: {len(resolved[source.id])} inbounds")


if __name__ == "__main__":
    main()
