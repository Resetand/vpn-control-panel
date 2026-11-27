from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.staticfiles import StaticFiles

from vpn_control_plane.config import Settings
from vpn_control_plane.crons.base import App, run_registered_cron_jobs, wire_cron_jobs
from vpn_control_plane.data.store import ControlPlaneStore
from vpn_control_plane.external_subscriptions.service import ExternalSubscriptionService
from vpn_control_plane.http.admin import admin_shell, make_admin_router
from vpn_control_plane.http.routes import build_subscription_service, create_router
from vpn_control_plane.telegram.bot import run_telegram_bot

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, *, start_telegram: bool = True) -> App:
    settings = settings or Settings()  # type: ignore[call-arg]
    store = ControlPlaneStore(settings.data_file)
    store.verify_ready()
    store.load_state()
    logger.info("Application configuration and state loaded")

    feeds = ExternalSubscriptionService(settings, store)

    @asynccontextmanager
    async def lifespan(_app: App) -> AsyncIterator[None]:
        bot_task = None
        external_subscriptions_task = None
        if start_telegram:
            logger.info("Starting Telegram bot background task")
            bot_task = asyncio.create_task(run_telegram_bot(settings, store))
            bot_task.add_done_callback(
                lambda completed_task: _log_background_task_failure("Telegram bot", completed_task)
            )
        logger.info("Starting external subscriptions refresh background task")
        external_subscriptions_task = asyncio.create_task(feeds.run_forever())
        external_subscriptions_task.add_done_callback(
            lambda completed_task: _log_background_task_failure("External subscriptions refresh", completed_task)
        )
        try:
            async with run_registered_cron_jobs(_app, settings, store):
                yield
        finally:
            if external_subscriptions_task is not None:
                logger.info("Stopping external subscriptions refresh background task")
                external_subscriptions_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await external_subscriptions_task
            if bot_task is not None:
                logger.info("Stopping Telegram bot background task")
                bot_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bot_task
            logger.info("Application shutdown complete")

    app = App(title="VPN Control Plane", lifespan=lifespan)
    app.state.settings = settings
    app.state.store = store
    wire_cron_jobs(app, settings)
    subscription_service = build_subscription_service(settings, store)
    admin_prefix = settings.admin_prefix
    app.include_router(make_admin_router(settings, store, feeds, subscription_service))
    dist = Path(__file__).parent / "admin" / "static"
    if not dist.is_dir():
        dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if (dist / "assets").is_dir():
        app.mount(f"{admin_prefix}/assets", StaticFiles(directory=dist / "assets"), name="admin-assets")

    @app.get(f"{admin_prefix}/{{path:path}}", include_in_schema=False)
    def admin_page(path: str) -> HTMLResponse:
        response = admin_shell(dist, path, admin_prefix)
        response.headers.update(
            {
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; "
                "base-uri 'self'; form-action 'self'",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            }
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith(f"{admin_prefix}/api/"):
            # Validation errors from secret fields can otherwise echo submitted credentials.
            return JSONResponse({"detail": "Проверьте поля запроса"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    app.include_router(create_router(settings, store, subscription_service))
    return app


def _log_background_task_failure(name: str, task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    exception = task.exception()
    if exception is not None:
        logger.error(
            "%s background task stopped unexpectedly",
            name,
            exc_info=(type(exception), exception, exception.__traceback__),
        )


# Third-party HTTP loggers emit one INFO line per request, including panel URLs with
# their non-default paths. Keep them quiet unless something goes wrong.
NOISY_LOGGERS = ("httpx", "httpcore")


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def main() -> None:
    configure_logging()
    uvicorn.run("vpn_control_plane.app:create_app", factory=True, host="0.0.0.0", port=8080)
