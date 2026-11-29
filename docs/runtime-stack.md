# Runtime Stack

The runtime is a small Compose stack: one Python service hosts the subscription API, admin panel and Telegram bot. The bundled nginx service terminates TLS for the public subscription routes and the administrative UI.

## Choices

- Python 3.12 for the application runtime.
- FastAPI for subscriptions, administrative operations and private health/backup routes.
- React, TypeScript and Mantine for the admin interface. Vite produces static assets during the Docker build.
- aiogram 3 for Telegram polling or future webhook handling.
- httpx for 3x-UI API calls and node subscription fetching.
- Pydantic v2 and pydantic-settings for environment settings and configuration validation.
- The host data directory (default `./data`) is mounted at `/app/data`.
- `control-plane.db` stores published configuration, revision history, feed cache and service credentials. SQLite Online Backup produces a consistent copy while the application runs.
- The default session database lives beside `control-plane.db`. The environment file holds `VPN_STORAGE_KEY` outside the data directory.
- nginx 1.27 Alpine for TLS termination and reverse proxying to the app across a dedicated Compose ingress network.
- pytest and pytest-asyncio for behavior-focused unit tests.
- Ruff and mypy for linting, formatting, and static checks.

## Notes

Core orchestration lives in Python. nginx renders `nginx/templates/subscription.conf.esh` at container startup through the official nginx template entrypoint; a tiny shell helper only normalizes the route and checks that mounted TLS files exist.
