from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vpn_control_plane.admin.configuration import (
    Change,
    ConfigurationOperation,
    Difference,
    Document,
    EditConflictError,
    EditError,
    PlannedOperation,
    affected_clients,
    assignment_effects,
    checked,
    differences,
    edit_operations,
    effective,
    fields_from,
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
    build_inbound_catalog,
    effective_inbound_tags,
    parse_external_subscription_ref,
)
from vpn_control_plane.data.relational import AdminScreen
from vpn_control_plane.data.revisions import ConfigurationRevision
from vpn_control_plane.data.store import ControlPlaneStore, RevisionConflictError, StateValidationError
from vpn_control_plane.data.subscription_types import DEFAULT_SUBSCRIPTION_TYPE
from vpn_control_plane.external_subscriptions.cache import ResolvedInboundsStore, match_reference
from vpn_control_plane.external_subscriptions.service import ExternalSubscriptionService
from vpn_control_plane.http.admin_auth import AdminAuth
from vpn_control_plane.provisioning import generate_subscription_id
from vpn_control_plane.subscription.service import SubscriptionService, subscription_link_name
from vpn_control_plane.sync.service import ClientSyncService
from vpn_control_plane.xui import XuiNodeClient
from vpn_control_plane.xui.client import XuiError

logger = logging.getLogger(__name__)

OWNER = "Владелец"
CHANGE_NAMES = {
    "settings": "Настройки подписок",
    "client": "Клиент",
    "node": "Узел",
    "inbound": "Подключение",
    "provider": "Внешняя подписка",
    "delete-client": "Удалён клиент",
    "delete-node": "Удалён узел",
    "delete-inbound": "Удалено подключение",
    "delete-provider": "Удалена внешняя подписка",
    "restore": "Восстановление версии",
}


class ApplyRequest(BaseModel):
    provider: str | None = None


class ConfigurationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    changes: list[ConfigurationOperation]


class DiscoveryRequest(BaseModel):
    key: str | None = None
    data: Document | None = None
    query: str | None = None
    draft: ConfigurationDraft | None = None


@dataclass
class ConfigurationEdit:
    raw: Document
    state: ControlPlaneState
    changes: list[Difference]
    affected: list[Document]
    keys: list[str | None]
    origins: dict[str, dict[str, str | None]]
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
        if not entry.get("uri", "").startswith("@"):
            entry.pop("uri", None)
    return config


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
            p.name: [r.model_dump(by_alias=True) for r in resolved.get(p.name, [])]
            for p in state.external_subscriptions
        }
        matches = {}
        for entry in state.external_inbounds:
            ref = parse_external_subscription_ref(entry.uri or "")
            if ref is not None:
                match = match_reference(ref, resolved.get(ref.name, []))
                matches[entry.tag] = {"label": match.label, "slug": match.slug} if match else None
        links = {}
        if include_links:
            clients = {client.id for client in state.clients}
            links = {
                c.id: {
                    type_id: subscriptions.public_url_for_client(c, type_id)
                    for type_id in state.subscription_types
                    if type_id in published.subscription_types
                }
                for c in published.clients
                if c.id in clients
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

    def published_configuration(screen: AdminScreen | None, client_id: str | None, tag: str | None) -> Document:
        state: ControlPlaneState | AdminConfiguration
        if screen is None:
            snapshot = store.snapshot()
            revision, state = snapshot.revision, store.validate_raw(snapshot.raw)
        else:
            revision, state = store.admin_configuration(screen, client_id=client_id, tag=tag)
        return {
            **configuration_view(revision.id, state, state, include_links=screen in (None, "client")),
            "application": application_report(revision),
        }

    @api.get("/state")
    async def read_configuration(
        screen: AdminScreen | None = None, clientId: str | None = None, tag: str | None = None
    ) -> Document:
        # An in-flight save or retry can still be writing its result.
        async with apply_lock:
            return await asyncio.to_thread(published_configuration, screen, clientId, tag)

    async def apply_configuration(before: ControlPlaneState | None, after: ControlPlaneState) -> list[Document]:
        sources = {p.name: p for p in before.external_subscriptions} if before else {}
        refresh = {p.name for p in after.external_subscriptions if sources.get(p.name) != p}
        results = []
        if refresh:
            try:
                statuses = await feeds.refresh_selected(refresh)
            except OSError:
                results.append(
                    {"name": "Внешние подписки", "ok": False, "detail": "Не удалось записать кэш источников"}
                )
            else:
                for name, ok in statuses.items():
                    results.append(
                        {"name": name, "ok": ok, "detail": "Источник обновлён" if ok else "Источник недоступен"}
                    )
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

    def prepare_draft(
        draft: ConfigurationDraft, *, require_node_id: bool = True
    ) -> tuple[int, ControlPlaneState, ConfigurationEdit]:
        snap = store.snapshot()
        current = store.validate_raw(snap.raw)
        current_clients = {client.id: client for client in current.clients}
        planned_client_ids: set[str] = set()
        operations = []
        for change in draft.changes:
            client_id = subscription_id = ""
            if change.kind == "client" and change.key is None:
                if change.requestId is None:
                    raise HTTPException(422, "Для нового клиента укажите requestId.")
                client_id = change.requestId.hex
                if client_id in planned_client_ids:
                    raise HTTPException(422, "Один requestId используется для нескольких новых клиентов.")
                planned_client_ids.add(client_id)
                prior_client = current_clients.get(client_id)
                subscription_id = (prior_client.sub_id if prior_client else None) or generate_subscription_id()
            if require_node_id and change.kind == "node" and change.key is None and change.data.get("id") is None:
                raise HTTPException(422, "Укажите ID нового узла.")
            historic = (
                store.read_revision(change.version) if change.kind == "restore" and change.version is not None else None
            )
            operations.append(PlannedOperation(change, client_id, subscription_id, historic.raw if historic else None))

        def project(raw: Document, original: ControlPlaneState, base_revision: int) -> ConfigurationEdit:
            working, keys, origins, restored_from = edit_operations(raw, operations)
            state = store.validate_raw(working)
            working = state.model_dump(mode="json", by_alias=True, exclude_none=True)
            changes = differences(raw, working)
            if (
                not changes
                and restored_from is not None
                and not store.same_revision_identities(base_revision, restored_from)
            ):
                changes.append(Difference(("Идентификаторы объектов",), "Текущие", f"Из версии {restored_from}"))
            return ConfigurationEdit(
                working if changes else raw,
                state,
                changes,
                affected_clients(original, state),
                keys,
                origins,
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
            unchanged = ConfigurationEdit(snap.raw, current, [], [], wanted.keys, {})
            concurrent = {item.path: item for item in differences(base.raw, snap.raw)}
            if wanted.restored_from is not None:
                if same_configuration(wanted.raw, snap.raw) and (
                    snap.revision.restored_from == wanted.restored_from
                    or store.same_revision_identities(snap.revision.id, wanted.restored_from)
                ):
                    return snap.revision.id, current, unchanged
                raise HTTPException(409, "Конфигурация изменилась. Проверьте восстановление заново.")
            if not wanted.changes or all(concurrent.get(item.path) == item for item in wanted.changes):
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
            raise HTTPException(422, "Проверьте обязательные поля, имена, ссылки и уникальность тегов.") from None

    async def commit_draft(draft: ConfigurationDraft, *, require_node_id: bool = True) -> Document:
        async with apply_lock:
            revision, before, proposed = await asyncio.to_thread(prepare_draft, draft, require_node_id=require_node_id)
            description = f"Изменения конфигурации · {len(draft.changes)}"
            key = proposed.keys[-1] if proposed.keys else None
            if len(draft.changes) == 1:
                change = draft.changes[0]
                description = CHANGE_NAMES[change.kind]
                if change.kind == "restore":
                    description += f" №{change.version}"
                if key:
                    description += " · " + key
            try:
                saved = await asyncio.to_thread(
                    store.commit,
                    proposed.raw,
                    expected_revision=revision,
                    actor=OWNER,
                    description=description,
                    apply=True,
                    restored_from=proposed.restored_from,
                    renames=proposed.origins,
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
            result["previousNames"] = {
                tag: entry.inbound.label for tag, entry in build_inbound_catalog(published).items()
            }
            result["previousTypeLabels"] = {
                code: profile.label for code, profile in published.subscription_types.items()
            }
        return result

    @api.post("/draft/commit")
    async def save_draft(draft: ConfigurationDraft) -> Document:
        return await commit_draft(draft)

    @api.post("/preview")
    def preview(change: Change) -> Document:
        revision, _, proposed = prepare_draft(
            ConfigurationDraft(revision=change.revision, changes=[change]), require_node_id=False
        )
        return {
            "revision": revision,
            "changes": [item.public() for item in proposed.changes],
            "affected": proposed.affected,
        }

    @api.post("/changes")
    async def save(change: Change) -> Document:
        result = await commit_draft(
            ConfigurationDraft(revision=change.revision, changes=[change]), require_node_id=False
        )
        result.pop("keys", None)
        return result

    @api.post("/apply")
    async def apply(body: ApplyRequest) -> Document:
        async with apply_lock:
            snap = await asyncio.to_thread(store.snapshot)
            if body.provider is not None:
                results = await feeds.refresh_selected({body.provider})
                if body.provider not in results:
                    raise HTTPException(404, "Источник отсутствует")
                ok = results[body.provider]
                return {
                    "revision": snap.revision.id,
                    "applicationStatus": "complete" if ok else "partial",
                    "application": [
                        {
                            "name": body.provider,
                            "ok": ok,
                            "detail": "Источник обновлён" if ok else "Источник недоступен",
                        }
                    ],
                }
            # A restart during the retry must not expose an earlier successful receipt.
            attempt = await asyncio.to_thread(store.begin_application, snap.revision.id)
            report = await apply_revision(snap.revision.id, attempt, None, store.validate_raw(snap.raw))
            return {
                "revision": snap.revision.id,
                "application": report["results"],
                "applicationStatus": report["status"],
            }

    @api.get("/history")
    def history(
        clientId: str | None = None,
        tag: str | None = None,
        before: int | None = Query(default=None, ge=1),
        limit: int = Query(default=30, ge=1, le=100),
    ) -> Document:
        revisions = store.list_revisions(
            before=before,
            limit=limit + 1,
            record=("client", clientId) if clientId is not None else ("inbound", tag) if tag is not None else None,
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
    def revision_changes(revision: int) -> Document:
        version = store.read_revision(revision)
        if version is None:
            raise HTTPException(404, "Версия отсутствует")
        prior = store.read_revision(revision - 1) if revision > 1 else None
        before = prior.raw if prior else {}
        type_labels = {}
        for raw in (before, version.raw):
            for type_id, profile in raw.get("subscriptionTypes", {}).items():
                try:
                    type_labels[type_id] = profile["label"]
                except (KeyError, ValueError):
                    type_labels[type_id] = type_id
        return {"changes": [d.public() for d in differences(before, version.raw)], "typeLabels": type_labels}

    @api.get("/clients/{client_id:path}/delivery")
    async def check_client_subscription(client_id: str, typeId: str = DEFAULT_SUBSCRIPTION_TYPE) -> Document:
        selection = await asyncio.to_thread(store.client_subscription, client_id, typeId)
        if selection is None:
            raise HTTPException(404, "Клиент отсутствует")
        state, record = selection
        if typeId not in state.subscription_types:
            raise HTTPException(404, "Тип подписки отсутствует")
        catalog = build_inbound_catalog(state)
        actual = await subscriptions.build_for_client(state, record, type_id=typeId)
        missing = []
        for tag in effective_inbound_tags(state, record, typeId):
            if tag in actual.delivered_tags:
                continue
            item = catalog[tag]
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
        request: DiscoveryRequest, collection: str, model: type[NodeRecord] | type[ExternalSubscriptionRecord]
    ) -> Document:
        data = request.data or {}
        try:
            key_field = "id" if collection == "nodes" else "name"
            row: Document = {}
            if request.key is not None:
                raw = prepare_draft(request.draft)[2].raw if request.draft else store.snapshot().raw
                row = dict(pick(raw.get(collection, []), key_field, request.key, numeric_id=collection == "nodes"))
            update_fields(row, checked(data, fields_from(model) - {"inbounds"}))
            return row
        except (ValueError, TypeError):
            raise HTTPException(422, "Проверьте параметры источника") from None

    @api.post("/discover/node")
    async def discover_node(request: DiscoveryRequest) -> Document:
        row = await asyncio.to_thread(discovery_settings, request, "nodes", NodeRecord)
        row.setdefault("id", 1)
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
    async def discover_provider(request: DiscoveryRequest) -> Document:
        row = await asyncio.to_thread(discovery_settings, request, "externalSubscriptions", ExternalSubscriptionRecord)
        try:
            source = ExternalSubscriptionRecord.model_validate(row)
            entries = await feeds.discover(source)
            match = None
            if request.query:
                ref = parse_external_subscription_ref(f"@{source.name}:{request.query}")
                if ref:
                    match = match_reference(ref, entries)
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
