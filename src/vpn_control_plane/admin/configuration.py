"""Apply administrator commands to configuration documents."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from vpn_control_plane.data.configuration import ENV_TEMPLATE_RE
from vpn_control_plane.data.models import (
    AdminConfiguration,
    ControlPlaneState,
    ExternalCatalogInbound,
    NodeCatalogInbound,
    SelectorKind,
    build_inbound_catalog,
    effective_inbound_ids,
    subscription_metadata,
)
from vpn_control_plane.data.subscription_types import normalize_subscription_metadata_patch
from vpn_control_plane.subscription.routing import is_valid_happ_routing

Document = dict[str, Any]


class CommandModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClientPatch(CommandModel):
    comment: str | None = None
    telegramId: str | None = None
    subscriptionInbounds: dict[UUID, list[UUID] | None] = Field(default_factory=dict)


class NodePatch(CommandModel):
    host: str | None = None
    port: int | None = None
    scheme: Literal["http", "https"] | None = None
    basePath: str | None = None
    label: str | None = None
    apiToken: str | None = None
    xuiFallbackClientEmail: str | None = None


class ProviderPatch(CommandModel):
    name: str | None = None
    url: str | None = None
    updateInterval: int | None = None
    inboundFilter: str | None = None


class InboundPatch(CommandModel):
    label: str | None = None
    critical: bool | None = None
    outage: bool | None = None
    nodeId: UUID | None = None
    xuiInboundId: int | None = None
    xuiFallbackClientEmail: str | None = None
    uri: str | None = None
    feedId: UUID | None = None
    selectorKind: SelectorKind | None = None
    selector: str | None = None


class SubscriptionTypePatch(CommandModel):
    label: str | None = None
    inboundIds: list[UUID] | None = None
    profileTitle: str | None = None
    profileUpdateInterval: int | None = None
    profileWebPageUrl: str | None = None
    subscriptionUserinfo: str | None = None
    supportUrl: str | None = None
    happProviderId: str | None = None
    announce: str | None = None
    routing: str | None = None
    routingEnable: bool | None = None


class ClientOperation(CommandModel):
    kind: Literal["create-client", "client"]
    id: UUID
    data: ClientPatch = Field(default_factory=ClientPatch)


class NodeOperation(CommandModel):
    kind: Literal["create-node", "node"]
    id: UUID
    data: NodePatch = Field(default_factory=NodePatch)


class ProviderOperation(CommandModel):
    kind: Literal["create-provider", "provider"]
    id: UUID
    data: ProviderPatch = Field(default_factory=ProviderPatch)


class InboundOperation(CommandModel):
    kind: Literal["create-inbound", "inbound"]
    id: UUID
    data: InboundPatch = Field(default_factory=InboundPatch)


class DeleteClient(CommandModel):
    kind: Literal["delete-client"]
    id: UUID


class DeleteFromCatalog(CommandModel):
    kind: Literal["delete-inbound", "delete-node", "delete-provider"]
    id: UUID
    replacement: UUID | None = None


class SettingsPatch(CommandModel):
    subscriptionTypes: dict[UUID, SubscriptionTypePatch]


class SettingsOperation(CommandModel):
    kind: Literal["settings"]
    data: SettingsPatch


class RestoreOperation(CommandModel):
    kind: Literal["restore"]
    version: int = Field(ge=1)
    clientId: UUID | None = None


ConfigurationOperation = Annotated[
    ClientOperation
    | NodeOperation
    | ProviderOperation
    | InboundOperation
    | DeleteClient
    | DeleteFromCatalog
    | SettingsOperation
    | RestoreOperation,
    Field(discriminator="kind"),
]


class EditError(ValueError):
    pass


class EditConflictError(EditError):
    pass


def patch_fields(patch: CommandModel) -> Document:
    data = patch.model_dump(mode="json", exclude_unset=True)
    if "${{" in json.dumps(data, ensure_ascii=False):
        raise EditError("Укажите значение поля вместо ссылки на переменную окружения")
    return data


def pick(rows: list[Document], entity_id: str) -> Document:
    for row in rows:
        if row["id"] == entity_id:
            return row
    raise EditError("Запись уже удалена или недоступна")


def update_fields(row: Document, data: Document) -> None:
    for field, value in data.items():
        if value is None:
            row.pop(field, None)
        else:
            row[field] = value


def rewrite_assignments(raw: Document, removed: set[str], replacement: str | None) -> None:
    if replacement in removed:
        raise EditError("Выберите другое подключение для замены")
    assignments = [(profile, "inboundIds") for profile in raw["subscriptionTypes"].values()]
    for client in raw.get("clients", []):
        overrides = client.get("subscriptionInbounds", {})
        assignments.extend((overrides, profile_id) for profile_id in overrides)
    for owner, field in assignments:
        inbound_ids = owner.get(field, [])
        if removed.intersection(inbound_ids):
            replaced = (replacement if inbound_id in removed else inbound_id for inbound_id in inbound_ids)
            owner[field] = list(dict.fromkeys(inbound_id for inbound_id in replaced if inbound_id is not None))


def edit_settings(raw: Document, data: Document) -> None:
    profiles = raw["subscriptionTypes"]
    updates = data["subscriptionTypes"]
    if updates.keys() - profiles.keys():
        raise EditError("Профиль подписки отсутствует")
    for profile_id, patch in updates.items():
        profile = profiles[profile_id]
        patch = normalize_subscription_metadata_patch(patch)
        routing = patch.get("routing")
        if routing is not None and routing != profile.get("routing") and not is_valid_happ_routing(routing):
            raise EditError("Укажите ссылку Happ с корректной конфигурацией маршрутизации")
        for field in ("profileWebPageUrl", "supportUrl", "subscriptionUserinfo", "happProviderId"):
            value = patch.get(field)
            if value and (not value.isascii() or not value.isprintable()):
                raise EditError(f"Поле {field} содержит недопустимые символы для заголовка подписки")
        update_fields(profile, patch)


def edit_client(row: Document, data: Document, profile_ids: set[str]) -> None:
    overrides = data.pop("subscriptionInbounds", {})
    if overrides.keys() - profile_ids:
        raise EditError("Профиль подписки отсутствует")
    update_fields(row, data)
    if overrides:
        assignments = row.get("subscriptionInbounds", {})
        update_fields(assignments, overrides)
        update_fields(row, {"subscriptionInbounds": assignments or None})


@dataclass(frozen=True)
class PlannedOperation:
    command: ConfigurationOperation
    subscription_id: str | None = None
    historic: Document | None = None


def edit_operations(raw: Document, operations: list[PlannedOperation]) -> tuple[Document, list[str | None], int | None]:
    working = deepcopy(raw)
    keys: list[str | None] = []
    restored_from = None
    for plan in operations:
        command = plan.command
        if isinstance(command, RestoreOperation):
            if plan.historic is None:
                raise EditError("Версия отсутствует")
            if command.clientId is None:
                working = deepcopy(plan.historic)
                restored_from = command.version
                keys.append(None)
            else:
                client_id = str(command.clientId)
                current = pick(working.get("clients", []), client_id)
                previous = pick(plan.historic.get("clients", []), client_id)
                update_fields(
                    current, {field: deepcopy(previous.get(field)) for field in ("comment", "subscriptionInbounds")}
                )
                keys.append(client_id)
        elif isinstance(command, SettingsOperation):
            edit_settings(working, patch_fields(command.data))
            keys.append(None)
        else:
            entity_id = str(command.id)
            edit_record(working, plan, command, entity_id)
            keys.append(entity_id)
    return working, keys, restored_from


type RecordOperation = (
    ClientOperation | NodeOperation | ProviderOperation | InboundOperation | DeleteClient | DeleteFromCatalog
)


def edit_record(raw: Document, plan: PlannedOperation, command: RecordOperation, entity_id: str) -> None:
    if isinstance(command, DeleteFromCatalog):
        removed = delete_from_catalog(raw, command, entity_id)
        if removed:
            rewrite_assignments(raw, removed, str(command.replacement) if command.replacement else None)
        return

    if isinstance(command, InboundOperation):
        edit_inbound(raw, command, entity_id)
        return

    if isinstance(command, ClientOperation | DeleteClient):
        rows = raw.setdefault("clients", [])
    elif isinstance(command, NodeOperation):
        rows = raw.setdefault("nodes", [])
    else:
        rows = raw.setdefault("externalSubscriptions", [])

    if isinstance(command, DeleteClient):
        rows.remove(pick(rows, entity_id))
        return

    creating = command.kind.startswith("create-")
    row = create_record(rows, entity_id) if creating else pick(rows, entity_id)
    data = patch_fields(command.data)
    if isinstance(command, ClientOperation):
        if creating:
            row.update(xuiEmail=command.id.hex, subId=plan.subscription_id)
        edit_client(row, data, set(raw["subscriptionTypes"]))
    else:
        update_fields(row, data)


def create_record(rows: list[Document], entity_id: str) -> Document:
    if any(row["id"] == entity_id for row in rows):
        raise EditConflictError("Запись с этим ID уже существует")
    row = {"id": entity_id}
    rows.append(row)
    return row


def inbound_groups(raw: Document) -> dict[str | None, tuple[Document, str]]:
    return {None: (raw, "externalInbounds"), **{node["id"]: (node, "inbounds") for node in raw.get("nodes", [])}}


def find_inbound(
    groups: dict[str | None, tuple[Document, str]], entity_id: str
) -> tuple[str | None, list[Document], Document]:
    for node_id, (owner, field) in groups.items():
        rows = owner.get(field, [])
        for row in rows:
            if row["id"] == entity_id:
                return node_id, rows, row
    raise EditError("Подключение отсутствует в каталоге")


def delete_from_catalog(raw: Document, command: DeleteFromCatalog, entity_id: str) -> set[str]:
    if command.kind == "delete-node":
        nodes = raw.get("nodes", [])
        node = pick(nodes, entity_id)
        nodes.remove(node)
        return {item["id"] for item in node.get("inbounds", [])}
    if command.kind == "delete-provider":
        providers = raw.get("externalSubscriptions", [])
        providers.remove(pick(providers, entity_id))
        external = raw.get("externalInbounds", [])
        removed = {row["id"] for row in external if row.get("feedId") == entity_id}
        if removed:
            raw["externalInbounds"] = [row for row in external if row["id"] not in removed]
        return removed
    _, rows, row = find_inbound(inbound_groups(raw), entity_id)
    rows.remove(row)
    return {entity_id}


def edit_inbound(raw: Document, operation: InboundOperation, entity_id: str) -> None:
    data = patch_fields(operation.data)
    groups = inbound_groups(raw)
    creating = operation.kind == "create-inbound"
    rows: list[Document]
    if creating:
        if any(row["id"] == entity_id for owner, field in groups.values() for row in owner.get(field, [])):
            raise EditConflictError("Подключение с этим ID уже существует")
        origin, rows, row = None, [], {"id": entity_id}
    else:
        origin, rows, row = find_inbound(groups, entity_id)

    target = data.pop("nodeId", origin)
    if target not in groups:
        raise EditError("Узел не найден")
    node_fields = {"xuiInboundId", "xuiFallbackClientEmail"}
    external_fields = {"uri", "feedId", "selectorKind", "selector"}
    if data.keys() & (node_fields if target is None else external_fields):
        raise EditError("Проверьте параметры выбранного источника подключения")
    if creating or origin != target:
        if not creating:
            rows.remove(row)
            update_fields(row, dict.fromkeys(node_fields if target is None else external_fields))
        owner, field = groups[target]
        owner.setdefault(field, []).append(row)
    if data.get("uri") is not None and data.get("feedId") is None:
        update_fields(row, dict.fromkeys(external_fields - {"uri"}))
    if data.get("feedId") is not None and data.get("uri") is None:
        row.pop("uri", None)
    update_fields(row, data)


@dataclass(frozen=True)
class Difference:
    path: tuple[str, ...]
    before: JsonValue
    after: JsonValue

    def public(self) -> Document:
        return {
            "path": list(self.path),
            "before": public_value(self.path, self.before),
            "after": public_value(self.path, self.after),
        }


def public_value(path: tuple[str, ...], value: JsonValue) -> JsonValue:
    if value is None:
        return None
    if path[-1] in {
        "apiToken",
        "subId",
        "legacySubId",
        "xuiEmail",
        "url",
        "uri",
        "routing",
        "basePath",
        "subscriptionUserinfo",
        "profileWebPageUrl",
        "supportUrl",
    }:
        return "••••"
    if path[-1] == "profileTitle" and (isinstance(value, dict) or ENV_TEMPLATE_RE.fullmatch(str(value))):
        return "••••"
    return value


ENTITY_COLLECTIONS = {"clients", "nodes", "inbounds", "externalInbounds", "externalSubscriptions"}


def differences(old: Document, new: Document) -> list[Difference]:
    changed = _differences(old, new)
    before, after = list(old.get("subscriptionTypes", {})), list(new.get("subscriptionTypes", {}))
    if before != after and set(before) == set(after):
        changed.append(Difference(("subscriptionTypes",), before, after))
    return changed


def _differences(old: Any, new: Any, path: tuple[str, ...] = ()) -> list[Difference]:
    if old == new:
        return []
    if len(path) == 3 and path[0] == "subscriptionTypes" and path[-1] == "profileTitle":
        return [Difference(path, old, new)]
    if isinstance(old, dict) or isinstance(new, dict):
        left = old if isinstance(old, dict) else {}
        right = new if isinstance(new, dict) else {}
        return [
            diff
            for key in sorted(left.keys() | right.keys())
            for diff in _differences(left.get(key), right.get(key), (*path, key))
        ]
    if path[-1] in ENTITY_COLLECTIONS and (isinstance(old, list) or isinstance(new, list)):
        before = {row["id"]: row for row in old or []}
        after = {row["id"]: row for row in new or []}
        changed = _differences(before, after, path)
        if before.keys() == after.keys() and list(before) != list(after):
            changed.append(Difference(path, list(before), list(after)))
        return changed
    return [Difference(path, old, new)]


def effective(state: ControlPlaneState | AdminConfiguration) -> dict[str, dict[str, list[str]]]:
    return {
        client.id: {
            profile_id: effective_inbound_ids(state, client, profile_id) for profile_id in state.subscription_types
        }
        for client in state.clients
    }


def affected_clients(before: ControlPlaneState, after: ControlPlaneState) -> list[Document]:
    assignments = {(client_id, profile_id) for client_id, profile_id, _, _ in assignment_effects(before, after)}
    previous_clients = {client.id: client for client in before.clients}
    current_clients = {client.id: client for client in after.clients}
    changed_metadata = {
        profile_id
        for profile_id in before.subscription_types.keys() & after.subscription_types.keys()
        if subscription_metadata(before, profile_id) != subscription_metadata(after, profile_id)
    }
    profile_ids = dict.fromkeys([*after.subscription_types, *before.subscription_types])
    result = []
    for client_id in sorted(previous_clients.keys() | current_clients.keys()):
        previous, current = previous_clients.get(client_id), current_clients.get(client_id)
        changed_link = (
            previous is not None
            and current is not None
            and (
                previous.effective_sub_id != current.effective_sub_id
                or previous.legacy_subscription_ids != current.legacy_subscription_ids
            )
        )
        profiles = [
            profile_id
            for profile_id in profile_ids
            if (client_id, profile_id) in assignments or profile_id in changed_metadata or changed_link
        ]
        if profiles:
            result.append({"id": client_id, "profiles": profiles})
    return result


def assignment_effects(before: ControlPlaneState, after: ControlPlaneState) -> list[tuple[str, str, object, object]]:
    def describe(state: ControlPlaneState) -> dict[str, dict[str, list[object]]]:
        sources = {provider.id: provider for provider in state.external_subscriptions}
        catalog: dict[str, object] = {}
        for inbound_id, entry in build_inbound_catalog(state).items():
            if isinstance(entry, ExternalCatalogInbound):
                provider = sources.get(entry.inbound.feed_id) if entry.inbound.feed_id else None
                catalog[inbound_id] = (entry.inbound, provider)
            elif isinstance(entry, NodeCatalogInbound):
                catalog[inbound_id] = (entry.inbound, entry.node.model_dump(exclude={"inbounds"}))
        return {
            client: {
                profile: [catalog[inbound_id] for inbound_id in inbound_ids]
                for profile, inbound_ids in profiles.items()
            }
            for client, profiles in effective(state).items()
        }

    left, right = describe(before), describe(after)
    effects: list[tuple[str, str, object, object]] = []
    for client_id in sorted(left.keys() | right.keys()):
        previous_types, current_types = left.get(client_id, {}), right.get(client_id, {})
        for profile_id in sorted(previous_types.keys() | current_types.keys()):
            previous, current = previous_types.get(profile_id), current_types.get(profile_id)
            if previous != current:
                effects.append((client_id, profile_id, previous, current))
    return effects
