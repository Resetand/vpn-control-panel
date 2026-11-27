# Runtime Stack

The runtime is a small Compose stack: one Python service hosts the subscription API, admin panel and Telegram bot. The bundled nginx service terminates TLS for the public subscription routes and the administrative UI.

## Choices

- Python 3.12 for the application runtime.
- FastAPI for subscriptions, administrative operations and private health/backup routes.
- React, TypeScript and Mantine for the admin interface. Vite produces static assets during the Docker build.
- aiogram 3 for Telegram polling or future webhook handling.
- httpx for 3x-UI API calls and node subscription fetching.
- Pydantic v2 and pydantic-settings for environment settings and JSON state validation.
- A data directory mounted at `/app/data`. The main stack uses `./data`, and the local stack uses `./local/data`.
- `latest.json` is a relative symlink to the active numbered JSON snapshot. The `.history/` subdirectory stores revision metadata, the rebuildable history index and application results.
- The default session database and external-subscription cache live beside the snapshots. The environment file stays outside the data directory.
- nginx 1.27 Alpine for TLS termination and reverse proxying to the app across a dedicated Compose ingress network.
- pytest and pytest-asyncio for behavior-focused unit tests.
- Ruff and mypy for linting, formatting, and static checks.

## Notes

Core orchestration lives in Python. nginx renders `nginx/templates/subscription.conf.esh` at container startup through the official nginx template entrypoint; a tiny shell helper only normalizes the route and checks that mounted TLS files exist.
