from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, RedirectResponse
from starlette.background import BackgroundTask

from vpn_control_plane.backup.data import DATA_BACKUP_FILE_NAME
from vpn_control_plane.catalog_metrics import CONTENT_TYPE as CATALOG_METRICS_CONTENT_TYPE
from vpn_control_plane.catalog_metrics import render_inbound_info
from vpn_control_plane.config import Settings
from vpn_control_plane.data import ControlPlaneStore
from vpn_control_plane.data.subscription_types import ABROAD_SUBSCRIPTION_TYPE, DEFAULT_SUBSCRIPTION_TYPE
from vpn_control_plane.subscription import (
    BuiltSubscription,
    SubscriptionService,
    UnknownSubscriptionClientError,
    UnknownSubscriptionTypeError,
    render_subscription_by_accept,
)

NEW_URL_HEADER = "new-url"
PROVIDER_ID_HEADER = "providerid"


def create_router(
    settings: Settings, store: ControlPlaneStore, subscription_service: SubscriptionService | None = None
) -> APIRouter:
    router = APIRouter()
    service = subscription_service or build_subscription_service(settings, store)
    legacy_routes = _legacy_subscription_routes(settings)

    @router.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/backup")
    def backup(authorization: str | None = Header(default=None)) -> Response:
        _authorize_backup(store, authorization)
        return _backup_response(store)

    # Served on the app port only: nginx publishes subscription routes and answers 404 to the rest.
    @router.get("/catalog/metrics")
    def catalog_metrics() -> Response:
        return Response(render_inbound_info(store.load_inbounds()), media_type=CATALOG_METRICS_CONTENT_TYPE)

    async def respond(request: Request, sub_id: str, accept: str | None, *, profile_code: str) -> Response:
        built_subscription = await _build_subscription_or_404(service, sub_id, profile_code=profile_code)
        should_update_url = _should_update_subscription_url(
            request.url.path,
            sub_id,
            built_subscription,
            service,
            legacy_routes,
        )
        if should_update_url and _accepts_html(accept):
            return RedirectResponse(built_subscription.public_url, status_code=status.HTTP_302_FOUND)

        response = render_subscription_by_accept(built_subscription, accept)
        _attach_subscription_headers(
            response,
            provider_id=built_subscription.metadata.happ_provider_id,
            new_url=built_subscription.public_url if should_update_url else None,
        )
        return response

    async def subscription(
        request: Request,
        sub_id: str,
        accept: str | None = Header(default=None),
        profile_code: Annotated[str, Query(alias="typeId")] = DEFAULT_SUBSCRIPTION_TYPE,
    ) -> Response:
        return await respond(request, sub_id, accept, profile_code=profile_code)

    async def abroad_subscription(
        request: Request,
        sub_id: str,
        accept: str | None = Header(default=None),
    ) -> Response:
        return await respond(request, sub_id, accept, profile_code=ABROAD_SUBSCRIPTION_TYPE)

    routes = _subscription_routes(settings)
    # Abroad routes go first: the catch-all {sub_id:path} would otherwise take "abroad/<token>" as a sub_id.
    for route in routes:
        router.add_api_route(f"{route}{ABROAD_SUBSCRIPTION_TYPE}/{{sub_id}}", abroad_subscription, methods=["GET"])
    for route in routes:
        router.add_api_route(f"{route}{{sub_id:path}}", subscription, methods=["GET"])
    return router


def build_subscription_service(settings: Settings, store: ControlPlaneStore) -> SubscriptionService:
    return SubscriptionService(store, public_base_url=settings.public_subscription_base_url)


def _backup_response(store: ControlPlaneStore) -> FileResponse:
    temp = TemporaryDirectory()
    path = Path(temp.name) / DATA_BACKUP_FILE_NAME
    try:
        store.online_backup(path)
        return FileResponse(
            path,
            media_type="application/vnd.sqlite3",
            filename=DATA_BACKUP_FILE_NAME,
            background=BackgroundTask(temp.cleanup),
        )
    except BaseException:
        temp.cleanup()
        raise


def _attach_subscription_headers(
    response: Response,
    *,
    provider_id: str | None,
    new_url: str | None,
) -> None:
    if provider_id:
        response.headers[PROVIDER_ID_HEADER] = provider_id
    if new_url:
        response.headers[NEW_URL_HEADER] = new_url


async def _build_subscription_or_404(
    subscription_service: SubscriptionService,
    sub_id: str,
    *,
    profile_code: str,
) -> BuiltSubscription:
    try:
        return await subscription_service.build(sub_id, profile_code=profile_code)
    except (UnknownSubscriptionClientError, UnknownSubscriptionTypeError) as exc:
        raise HTTPException(status_code=404, detail="subscription not found") from exc


def _should_update_subscription_url(
    path: str,
    requested_sub_id: str,
    subscription: BuiltSubscription,
    subscription_service: SubscriptionService,
    legacy_routes: tuple[str, ...],
) -> bool:
    return _is_legacy_subscription_path(path, legacy_routes) or not subscription_service.is_public_token_for_client(
        requested_sub_id,
        subscription.client,
    )


def _is_legacy_subscription_path(path: str, legacy_routes: tuple[str, ...]) -> bool:
    return any(path.startswith(route) for route in legacy_routes)


def _subscription_routes(settings: Settings) -> list[str]:
    routes = dict.fromkeys([settings.subscription_route, *settings.subscription_legacy_routes])
    return sorted(routes, key=len, reverse=True)


def _legacy_subscription_routes(settings: Settings) -> tuple[str, ...]:
    return tuple(route for route in settings.subscription_legacy_routes if route != settings.subscription_route)


def _accepts_html(accept: str | None) -> bool:
    if not accept:
        return False
    return any(item.split(";", 1)[0].strip() == "text/html" for item in accept.lower().split(","))


def _authorize_backup(store: ControlPlaneStore, authorization: str | None) -> None:
    if not store.backup_enabled():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="backup token is not configured")
    scheme, separator, token = (authorization or "").partition(" ")
    if separator != " " or scheme.lower() != "bearer" or not store.authorize_backup(token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid backup token")
