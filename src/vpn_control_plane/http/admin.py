from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import Field, ValidationError

from vpn_control_plane.admin.configuration import (
    ENTITY_COLLECTIONS,
    ClientOperation,
    CommandModel,
    ConfigurationOperation,
    Difference,
    Document,
    EditConflictError,
    EditError,
    InboundOperation,
    NodeOperation,
    NodePatch,
    PlannedOperation,
    ProviderOperation,
    ProviderPatch,
    RestoreOperation,
    affected_clients,
    assignment_effects,
    differences,
    edit_operations,
    effective,
    patch_fields,
    pick,
    update_fields,
)
from vpn_control_plane.config import Settings
from vpn_control_plane.data.configuration import same_configuration
from vpn_control_plane.data.models import (
    AdminConfiguration,
    ControlPlaneState,
    ExternalSubscriptionRecord,
    NodeCatalogInbound,
    NodeRecord,
    SelectorKind,
    build_inbound_catalog,
    effective_inbound_ids,
)
from vpn_control_plane.data.relational import AdminScreen
from vpn_control_plane.data.revisions import ConfigurationRevision, RecordKind
from vpn_control_plane.data.store import ControlPlaneStore, RevisionConflictError, StateValidationError
from vpn_control_plane.external_subscriptions.cache import ResolvedInboundsStore, match_reference, source_definition
from vpn_control_plane.external_subscriptions.service import ExternalSubscriptionService
from vpn_control_plane.http.admin_auth import AdminAuth
from vpn_control_plane.provisioning import generate_subscription_id
from vpn_control_plane.subscription.service import SubscriptionService, subscription_link_name
from vpn_control_plane.sync.service import ClientSyncService
from vpn_control_plane.xui import XuiNodeClient
from vpn_control_plane.xui.client import XuiError

logger = logging.getLogger(__name__)

OWNER = "Владелец"
CREATION_RECORDS: dict[str, RecordKind] = {
    "create-client": "client",
    "create-node": "node",
    "create-inbound": "inbound",
    "create-provider": "provider",
}
CHANGE_NAMES = {
    "settings": "Настройки подписок",
    "create-client": "Создан клиент",
    "client": "Клиент",
    "create-node": "Создан узел",
    "node": "Узел",
    "create-inbound": "Создано подключение",
    "inbound": "Подключение",
    "create-provider": "Создана внешняя подписка",
    "provider": "Внешняя подписка",
    "delete-client": "Удалён клиент",
    "delete-node": "Удалён узел",
    "delete-inbound": "Удалено подключение",
    "delete-provider": "Удалена внешняя подписка",
    "restore": "Восстановление версии",
}


class ApplyRequest(CommandModel):
    pass


class ConfigurationDraft(CommandModel):
    revision: int = Field(ge=1)
    changes: list[ConfigurationOperation]


class DiscoveryRequest[Patch: CommandModel](CommandModel):
    id: UUID | None = None
    data: Patch | None = None
    draft: ConfigurationDraft | None = None


class ProviderDiscoveryRequest(DiscoveryRequest[ProviderPatch]):
    selectorKind: SelectorKind | None = None
    selector: str | None = None


class StateScope(CommandModel):
    screen: AdminScreen | Literal["inbound"] | None = None
    clientId: UUID | None = None
    inboundId: UUID | None = None


class HistoryScope(CommandModel):
    clientId: UUID | None = None
    inboundId: UUID | None = None
    nodeId: UUID | None = None
    feedId: UUID | None = None
    profileId: UUID | None = None

    def record(self) -> tuple[RecordKind, str] | None:
        ids: list[tuple[RecordKind, UUID | None]] = [
            ("client", self.clientId),
            ("inbound", self.inboundId),
            ("node", self.nodeId),
            ("provider", self.feedId),
            ("subscription", self.profileId),
        ]
        selected = [(kind, str(value)) for kind, value in ids if value is not None]
        if len(selected) > 1:
            raise HTTPException(422, "Выберите одну запись для фильтра истории")
        return selected[0] if selected else None


class HistoryPage(HistoryScope):
    before: int | None = Field(default=None, ge=1)
    limit: int = Field(default=30, ge=1, le=100)


@dataclass
class ConfigurationEdit:
    raw: Document
    state: ControlPlaneState
    changes: list[Difference]
    affected: list[Document]
    keys: list[str | None]
    restored_from: int | None = None


def public_config(state: ControlPlaneState | AdminConfiguration) -> Document:
    config = state.model_dump(mode="json", by_alias=True, exclude_none=True)
    for client in config["clients"]:
        client.pop("subId", None)
        client.pop("legacySubId", None)
    for node in config["nodes"]:
        node.pop("apiToken", None)
    for provider in config["externalSubscriptions"]:
        provider.pop("url", None)
    for entry in config["externalInbounds"]:
        entry.pop("uri", None)
    return config


def feed_result(name: str, ok: bool) -> Document:
    return {"name": name, "ok": ok, "detail": "Источник обновлён" if ok else "Источник недоступен"}


def entity_names(raw: Document) -> dict[str, str]:
    result = {}
    for client in raw.get("clients", []):
        result[client["id"]] = client.get("comment") or client["id"][:8]
    for node in raw.get("nodes", []):
        result[node["id"]] = node.get("label") or node["host"]
        for entry in node.get("inbounds", []):
            result[entry["id"]] = entry["label"]
    result.update((entry["id"], entry["label"]) for entry in raw.get("externalInbounds", []))
    result.update((feed["id"], feed["name"]) for feed in raw.get("externalSubscriptions", []))
    return result


def names_for_changes(changes: list[Difference], names: dict[str, str]) -> dict[str, str]:
    referenced: set[str] = set()
    for change in changes:
        referenced.update(change.path)
        field = change.path[-1]
        if field not in ENTITY_COLLECTIONS | {"subscriptionTypes", "feedId", "inboundIds"} and (
            len(change.path) != 4 or change.path[0] != "clients" or change.path[2] != "subscriptionInbounds"
        ):
            continue
        for value in (change.before, change.after):
            if isinstance(value, str):
                referenced.add(value)
            elif isinstance(value, list):
                referenced.update(item for item in value if isinstance(item, str))
    return {identity: name for identity, name in names.items() if identity in referenced}


def concerns_record(difference: Difference, record: tuple[RecordKind, str]) -> bool:
    kind, entity_id = record
    path = difference.path
    if kind == "inbound":
        return path[:2] == ("externalInbounds", entity_id) or (
            len(path) >= 4 and path[0] == "nodes" and path[2:4] == ("inbounds", entity_id)
        )
    collections = {
        "client": "clients",
        "node": "nodes",
        "provider": "externalSubscriptions",
        "subscription": "subscriptionTypes",
    }
    return path[:2] == (collections[kind], entity_id)


def make_admin_router(
    settings: Settings, store: ControlPlaneStore, feeds: ExternalSubscriptionService, subscriptions: SubscriptionService
) -> APIRouter:
    router = APIRouter()
    auth = AdminAuth(settings)
    router.include_router(auth.router)
    api = APIRouter(prefix=f"{settings.admin_prefix}/api", dependencies=[Depends(auth.require_session)])
    cache = ResolvedInboundsStore(store)
    apply_lock = asyncio.Lock()

    def configuration_view(
        revision: int,
        state: ControlPlaneState | AdminConfiguration,
        published: ControlPlaneState | AdminConfiguration,
        *,
        include_links: bool = True,
    ) -> Document:
        resolved = cache.load_labels(state.external_subscriptions)
        available = {
            provider.id: [entry.model_dump(by_alias=True) for entry in resolved.get(provider.id, [])]
            for provider in state.external_subscriptions
        }
        matches: Document = {}
        for entry in state.external_inbounds:
            if entry.feed_id is not None and entry.selector_kind is not None and entry.selector is not None:
                match = match_reference(entry.selector_kind, entry.selector, resolved.get(entry.feed_id, []))
                matches[entry.id] = {"label": match.label, "slug": match.slug} if match else None
        links = {}
        if include_links:
            clients = {client.id for client in state.clients}
            links = {
                client.id: {
                    profile_id: subscriptions.public_url_for_client(
                        client, published.subscription_types[profile_id].code
                    )
                    for profile_id in state.subscription_types
                    if profile_id in published.subscription_types
                }
                for client in published.clients
                if client.id in clients
            }
        return {
            "revision": revision,
            "config": public_config(state),
            "effective": effective(state),
            "links": links,
            "resolved": available,
            "matches": matches,
        }

    def application_report(revision: ConfigurationRevision) -> Document:
        report = store.read_application(revision.id)
        if report is not None:
            return report
        return {"status": "not_requested", "results": []}

    def published_configuration(
        screen: AdminScreen | Literal["inbound"] | None, client_id: str | None, inbound_id: str | None
    ) -> Document:
        state: ControlPlaneState | AdminConfiguration
        if screen is None:
            snapshot = store.snapshot()
            revision, state = snapshot.revision, store.validate_raw(snapshot.raw)
        else:
            projection = "history" if screen == "inbound" else screen
            revision, state = store.admin_configuration(projection, client_id=client_id, inbound_id=inbound_id)
            if screen == "client" and client_id is not None and not state.clients:
                raise HTTPException(404, "Клиент отсутствует")
            if screen == "inbound" and not (state.nodes or state.external_inbounds):
                raise HTTPException(404, "Подключение отсутствует")
        return {
            **configuration_view(revision.id, state, state, include_links=screen in (None, "client")),
            "application": application_report(revision),
        }

    @api.get("/state")
    async def read_configuration(scope: Annotated[StateScope, Query()]) -> Document:
        # An in-flight save or retry can still be writing its result.
        async with apply_lock:
            return await asyncio.to_thread(
                published_configuration,
                scope.screen,
                str(scope.clientId) if scope.clientId else None,
                str(scope.inboundId) if scope.inboundId else None,
            )

    async def apply_configuration(before: ControlPlaneState | None, after: ControlPlaneState) -> list[Document]:
        previous_feeds = (
            {provider.id: source_definition(provider) for provider in before.external_subscriptions} if before else {}
        )
        changed_feeds = {
            provider.id: provider.name
            for provider in after.external_subscriptions
            if previous_feeds.get(provider.id) != source_definition(provider)
        }
        results = []
        if changed_feeds:
            try:
                statuses = await feeds.refresh_selected(set(changed_feeds))
            except OSError:
                results.append(
                    {"name": "Внешние подписки", "ok": False, "detail": "Не удалось записать кэш источников"}
                )
            else:
                results.extend(feed_result(changed_feeds[feed_id], ok) for feed_id, ok in statuses.items())
        report = await ClientSyncService(store, default_vless_flow=settings.default_vless_flow).sync(
            previous=before, current=after
        )
        for node in after.nodes:
            if node.id in report.node_results:
                ok = report.node_results[node.id]
                results.append(
                    {
                        "name": node.label or node.host,
                        "ok": ok,
                        "detail": "Настройки применены" if ok else "Не удалось синхронизировать узел",
                    }
                )
        return results

    async def apply_revision(
        revision: int, attempt: int, before: ControlPlaneState | None, after: ControlPlaneState
    ) -> Document:
        try:
            results = await apply_configuration(before, after)
        except Exception:
            # The configuration was committed before contacting remote services.
            logger.exception("Could not finish applying configuration revision %d", revision)
            results = [{"name": "Синхронизация", "ok": False, "detail": "Не удалось завершить применение"}]
        status = "complete" if all(item["ok"] for item in results) else "partial"
        report = {"status": status, "results": results}
        try:
            await asyncio.to_thread(store.finish_application, attempt, report)
        except (OSError, StateValidationError):
            logger.exception("Could not persist application result for revision %d", revision)
            report = {
                "status": "partial",
                "results": [
                    *results,
                    {
                        "name": "История применения",
                        "ok": False,
                        "detail": "Не удалось записать результат. Повторите применение.",
                    },
                ],
            }
        return report

    def prepare_draft(draft: ConfigurationDraft) -> tuple[int, ControlPlaneState, ConfigurationEdit]:
        snap = store.snapshot()
        current = store.validate_raw(snap.raw)
        current_clients = {client.id: client for client in current.clients}
        operations = []
        creations: set[tuple[RecordKind, str]] = set()
        for command in draft.changes:
            if (
                isinstance(command, ClientOperation | NodeOperation | InboundOperation | ProviderOperation)
                and (kind := CREATION_RECORDS.get(command.kind)) is not None
            ):
                record = (kind, str(command.id))
                if record in creations:
                    raise HTTPException(409, "Черновик повторно использует ID новой записи.")
                creations.add(record)
            subscription_id = None
            if isinstance(command, ClientOperation) and command.kind == "create-client":
                previous = current_clients.get(str(command.id))
                subscription_id = (previous.sub_id if previous else None) or generate_subscription_id()
            historic = store.read_revision(command.version) if isinstance(command, RestoreOperation) else None
            operations.append(PlannedOperation(command, subscription_id, historic.raw if historic else None))

        def project(raw: Document, original: ControlPlaneState, revision: int) -> ConfigurationEdit:
            for record in creations:
                # Check against this projection's revision so an active replay can be recognized against its own base.
                if store.list_revisions(before=revision + 1, limit=1, record=record):
                    raise EditConflictError("ID уже принадлежал опубликованной записи.")
            working, keys, restored_from = edit_operations(raw, operations)
            state = store.validate_raw(working)
            working = state.model_dump(mode="json", by_alias=True, exclude_none=True)
            changes = differences(raw, working)
            return ConfigurationEdit(
                working if changes else raw,
                state,
                changes,
                affected_clients(original, state),
                keys,
                restored_from,
            )

        try:
            if snap.revision.id == draft.revision:
                return snap.revision.id, current, project(snap.raw, current, snap.revision.id)
            base = store.read_revision(draft.revision)
            if base is None:
                raise HTTPException(409, "Конфигурация изменилась. Проверьте обновлённые данные.")
            original = store.validate_raw(base.raw)
            wanted = project(base.raw, original, base.revision.id)
            unchanged = ConfigurationEdit(snap.raw, current, [], [], wanted.keys)
            concurrent = {item.path: item for item in differences(base.raw, snap.raw)}
            if wanted.restored_from is not None:
                if same_configuration(wanted.raw, snap.raw):
                    return snap.revision.id, current, unchanged
                raise HTTPException(409, "Конфигурация изменилась. Проверьте восстановление заново.")
            if wanted.changes and all(concurrent.get(item.path) == item for item in wanted.changes):
                return snap.revision.id, current, unchanged
            try:
                latest = project(snap.raw, current, snap.revision.id)
            except (ValueError, TypeError, KeyError):
                raise HTTPException(409, "Данные изменились после открытия формы.") from None
            if latest.changes != wanted.changes or assignment_effects(current, latest.state) != assignment_effects(
                original, wanted.state
            ):
                raise HTTPException(409, "Конфигурация изменилась. Проверьте затронутые поля и назначения.")
            return snap.revision.id, current, latest
        except EditConflictError as exc:
            raise HTTPException(409, str(exc)) from None
        except EditError as exc:
            raise HTTPException(422, str(exc)) from None
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, "Проверьте обязательные поля, имена, ссылки и уникальность записей.") from None

    async def commit_draft(draft: ConfigurationDraft) -> Document:
        async with apply_lock:
            revision, before, proposed = await asyncio.to_thread(prepare_draft, draft)
            description = f"Изменения конфигурации · {len(draft.changes)}"
            key = proposed.keys[-1] if proposed.keys else None
            if len(draft.changes) == 1:
                change = draft.changes[0]
                description = CHANGE_NAMES[change.kind]
                if isinstance(change, RestoreOperation):
                    description += f" №{change.version}"
                if key:
                    name = entity_names(proposed.raw).get(key) or entity_names(public_config(before)).get(key)
                    if name:
                        description += " · " + name
            try:
                saved = await asyncio.to_thread(
                    store.commit,
                    proposed.raw,
                    expected_revision=revision,
                    actor=OWNER,
                    description=description,
                    apply=True,
                    restored_from=proposed.restored_from,
                )
            except RevisionConflictError:
                raise HTTPException(409, "Конфигурация изменилась. Обновите предпросмотр.") from None
            if saved.id == revision:
                report = await asyncio.to_thread(application_report, saved)
            else:
                # A delta can rely only on a previously confirmed configuration.
                previous_report = await asyncio.to_thread(store.read_application, revision)
                confirmed = previous_report is not None and previous_report["status"] == "complete"
                needs_full_apply = not confirmed and (before.nodes or before.external_subscriptions)
                attempt = await asyncio.to_thread(store.publication_attempt, saved.id)
                report = await apply_revision(saved.id, attempt, None if needs_full_apply else before, proposed.state)
            return {
                "revision": saved.id,
                "key": key,
                "keys": proposed.keys,
                "application": report["results"],
                "applicationStatus": report["status"],
            }

    @api.post("/draft/preview")
    def preview_draft(draft: ConfigurationDraft, scoped: bool = False) -> Document:
        revision, published, proposed = prepare_draft(draft)
        result = {
            **configuration_view(revision, proposed.state, published, include_links=not scoped),
            "changes": [item.public() for item in proposed.changes],
            "affected": proposed.affected,
            "keys": proposed.keys,
        }
        if scoped:
            result["previousNames"] = entity_names(public_config(published))
            result["previousTypeLabels"] = {
                profile_id: profile.label for profile_id, profile in published.subscription_types.items()
            }
        return result

    @api.post("/draft/commit")
    async def save_draft(draft: ConfigurationDraft) -> Document:
        return await commit_draft(draft)

    @api.post("/apply")
    async def apply(body: ApplyRequest | None = None) -> Document:
        async with apply_lock:
            snap = await asyncio.to_thread(store.snapshot)
            # A restart during the retry must not expose an earlier successful receipt.
            attempt = await asyncio.to_thread(store.begin_application, snap.revision.id)
            report = await apply_revision(snap.revision.id, attempt, None, store.validate_raw(snap.raw))
            return {
                "revision": snap.revision.id,
                "application": report["results"],
                "applicationStatus": report["status"],
            }

    @api.post("/feeds/{feed_id}/refresh")
    async def refresh_feed(feed_id: UUID) -> Document:
        async with apply_lock:
            snap = await asyncio.to_thread(store.snapshot)
            state = store.validate_raw(snap.raw)
            provider = next((item for item in state.external_subscriptions if item.id == str(feed_id)), None)
            if provider is None:
                raise HTTPException(404, "Источник отсутствует")
            results = await feeds.refresh_selected({provider.id})
            if provider.id not in results:
                raise HTTPException(404, "Источник отсутствует")
            ok = results[provider.id]
            return {
                "revision": snap.revision.id,
                "applicationStatus": "complete" if ok else "partial",
                "application": [feed_result(provider.name, ok)],
            }

    @api.get("/history")
    def history(scope: Annotated[HistoryPage, Query()]) -> Document:
        limit = scope.limit
        revisions = store.list_revisions(
            before=scope.before,
            limit=limit + 1,
            record=scope.record(),
        )
        return {
            "items": [
                {
                    "revision": v.id,
                    "actor": v.actor,
                    "description": v.description,
                    "createdAt": v.created_at,
                    "restoredFrom": v.restored_from,
                }
                for v in revisions[:limit]
            ],
            "nextBefore": revisions[limit - 1].id if len(revisions) > limit else None,
        }

    @api.get("/history/{revision}")
    def revision_changes(revision: int, scope: Annotated[HistoryScope, Query()]) -> Document:
        record = scope.record()
        version = store.read_revision(revision)
        if version is None:
            raise HTTPException(404, "Версия отсутствует")
        prior = store.read_revision(revision - 1) if revision > 1 else None
        before = prior.raw if prior else {}
        type_labels: dict[str, str] = {}
        names: dict[str, str] = {}
        for raw in (before, version.raw):
            type_labels.update(
                (profile_id, profile["label"]) for profile_id, profile in raw.get("subscriptionTypes", {}).items()
            )
            names.update(entity_names(raw))
        changes = [
            difference
            for difference in differences(before, version.raw)
            if record is None or concerns_record(difference, record)
        ]
        return {
            "changes": [difference.public() for difference in changes],
            "typeLabels": type_labels,
            "names": names_for_changes(changes, names),
        }

    @api.get("/clients/{client_id}/delivery")
    async def check_client_subscription(client_id: UUID, profileId: UUID) -> Document:
        profile_id = str(profileId)
        selection = await asyncio.to_thread(store.client_subscription, str(client_id), profile_id)
        if selection is None:
            raise HTTPException(404, "Клиент отсутствует")
        state, record = selection
        if profile_id not in state.subscription_types:
            raise HTTPException(404, "Профиль подписки отсутствует")
        catalog = build_inbound_catalog(state)
        actual = await subscriptions.build_for_client(state, record, profile_id=profile_id)
        missing = []
        for inbound_id in effective_inbound_ids(state, record, profile_id):
            if inbound_id in actual.delivered_inbound_ids:
                continue
            item = catalog[inbound_id]
            if isinstance(item, NodeCatalogInbound):
                reason = "узел недоступен" if item.node.id in actual.failed_node_ids else "3x-ui не вернула ссылку"
            else:
                reason = "в источнике нет подходящей записи"
            missing.append(f"{item.inbound.label} — {reason}")
        return {
            "url": actual.public_url,
            "labels": [subscription_link_name(link, index) for index, link in enumerate(actual.links)],
            "missing": missing,
        }

    def discovery_settings(
        request: DiscoveryRequest[NodePatch] | ProviderDiscoveryRequest, collection: str
    ) -> Document:
        try:
            entity_id = str(request.id) if request.id else str(uuid4())
            row: Document = {"id": entity_id}
            if request.id is not None:
                raw = prepare_draft(request.draft)[2].raw if request.draft else store.snapshot().raw
                row = dict(pick(raw.get(collection, []), entity_id))
            if request.data is not None:
                update_fields(row, patch_fields(request.data))
            return row
        except (ValueError, TypeError):
            raise HTTPException(422, "Проверьте параметры источника") from None

    @api.post("/discover/node")
    async def discover_node(request: DiscoveryRequest[NodePatch]) -> Document:
        row = await asyncio.to_thread(discovery_settings, request, "nodes")
        try:
            client = XuiNodeClient(NodeRecord.model_validate(row), timeout=8.0)
            try:
                nodes = await client.list_inbounds()
            finally:
                await client.close()
            return {
                "inbounds": [{"id": ib.id, "remark": ib.raw.get("remark", ""), "protocol": ib.protocol} for ib in nodes]
            }
        except ValidationError:
            raise HTTPException(422, "Укажите корректный адрес, порт и токен узла") from None
        except (XuiError, httpx.HTTPError, ValueError):
            raise HTTPException(
                502, "Не удалось получить список inbound из 3x-ui. Проверьте адрес узла и API-токен."
            ) from None

    @api.post("/discover/provider")
    async def discover_provider(request: ProviderDiscoveryRequest) -> Document:
        row = await asyncio.to_thread(discovery_settings, request, "externalSubscriptions")
        try:
            source = ExternalSubscriptionRecord.model_validate(row)
            entries = await feeds.discover(source)
            match = None
            if request.selectorKind is not None and request.selector is not None:
                match = match_reference(request.selectorKind, request.selector, entries)
            return {
                "entries": [entry.model_dump(exclude={"uri", "updated_at"}) for entry in entries],
                "match": match.model_dump(exclude={"uri", "updated_at"}) if match else None,
            }
        except (ValidationError, ValueError):
            raise HTTPException(422, "Проверьте адрес источника и фильтр") from None
        except httpx.HTTPError:
            raise HTTPException(502, "Источник не ответил. Проверьте адрес и повторите.") from None

    router.include_router(api)
    return router


def admin_shell(dist: Path, path: str, prefix: str) -> HTMLResponse:
    if path.split("/", 1)[0] in {"api", "assets"}:
        raise HTTPException(404)
    index = dist / "index.html"
    if not index.is_file():
        raise HTTPException(503, "Интерфейс ещё не собран")
    html = index.read_text(encoding="utf-8").replace('<base href="/admin/">', f'<base href="{prefix}/">', 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})
