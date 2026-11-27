"""Configuration edits on the original document. Only fields owned by an action are replaced."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from vpn_control_plane.data.configuration import ENV_TEMPLATE_RE, resolve_env_templates
from vpn_control_plane.data.models import (
    ClientRecord,
    ControlPlaneState,
    ExternalCatalogInbound,
    ExternalInboundRecord,
    ExternalSubscriptionRecord,
    NodeCatalogInbound,
    NodeInboundRecord,
    NodeRecord,
    StateModel,
    SubscriptionType,
    build_inbound_catalog,
    effective_inbound_tags,
    parse_external_subscription_ref,
    subscription_metadata,
)
from vpn_control_plane.data.subscription_types import (
    normalize_subscription_metadata_patch,
    normalize_subscription_types,
)
from vpn_control_plane.subscription.routing import is_valid_happ_routing

Document = dict[str, Any]
Kind = Literal[
    "client",
    "node",
    "inbound",
    "provider",
    "settings",
    "delete-client",
    "delete-node",
    "delete-inbound",
    "delete-provider",
    "restore",
]


class ConfigurationOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    requestId: UUID | None = None
    revision: int | None = Field(default=None, ge=1)
    key: str | None = None
    data: Document = Field(default_factory=dict)
    nodeId: int | None = None
    replacement: str | None = None
    version: int | None = None
    clientId: str | None = None


class Change(ConfigurationOperation):
    revision: int = Field(ge=1)


class EditError(ValueError):
    pass


class EditConflictError(EditError):
    pass


NODE_ID = TypeAdapter(int)


def fields_from(model: type[StateModel]) -> set[str]:
    return {field.alias or name for name, field in model.model_fields.items()}


# Existing JSON accepts both Pydantic field names and wire aliases. Work in the wire
# vocabulary and preserve original spellings when writing back an edited document.
ALIASES: dict[str, str] = {
    name: info.alias or name
    for model in (
        ControlPlaneState,
        ClientRecord,
        NodeRecord,
        NodeInboundRecord,
        ExternalInboundRecord,
        ExternalSubscriptionRecord,
        SubscriptionType,
    )
    for name, info in model.model_fields.items()
    if info.alias
}
SUBSCRIPTION_MAPS = {"subscriptionTypes", "subscriptionInbounds"}


def canonical(value: Any, field: str = "") -> Any:
    if isinstance(value, list):
        return [canonical(item) for item in value]
    if isinstance(value, dict):
        if field in SUBSCRIPTION_MAPS:
            return {key: canonical(item) for key, item in value.items()}
        result = {}
        for key, item in value.items():
            alias = ALIASES.get(key) or key
            result[alias] = canonical(item, alias)
        return result
    return value


def original_keys(edited: Any, original: Any, field: str = "", *, renamed: tuple[str, str] | None = None) -> Any:
    if isinstance(original, dict) and isinstance(edited, dict):
        if field in SUBSCRIPTION_MAPS:
            return {key: original_keys(value, original.get(key), renamed=renamed) for key, value in edited.items()}
        spellings = {ALIASES.get(key, key): key for key in original}
        return {
            spellings.get(key, key): original_keys(value, original.get(spellings.get(key, key)), key, renamed=renamed)
            for key, value in edited.items()
        }
    if isinstance(original, list) and isinstance(edited, list) and field in COLLECTION_KEYS:
        identity = COLLECTION_KEYS[field]
        previous = {_identity(item[identity], numeric_id=field == "nodes"): item for item in original}
        if renamed and identity in {"tag", "name"} and renamed[0] in previous and renamed[1] not in previous:
            previous[renamed[1]] = previous[renamed[0]]
        return [
            original_keys(item, previous.get(_identity(item[identity], numeric_id=field == "nodes")), renamed=renamed)
            for item in edited
        ]
    return edited


def checked(data: Document, fields: set[str]) -> Document:
    if data.keys() - fields:
        raise EditError("Форма содержит неизвестные поля")
    # Existing environment bindings may survive the edit; a web form may not create
    # a new path from an arbitrary process secret to a public subscription.
    if "${{" in json.dumps(data, ensure_ascii=False):
        raise EditError("Новые ссылки на окружение задаются на сервере")
    return data


def _identity(value: Any, *, numeric_id: bool = False) -> str:
    resolved = resolve_env_templates(value)
    if numeric_id:
        return str(NODE_ID.validate_python(resolved))
    if not isinstance(resolved, str):
        raise EditError("Проверьте идентификатор записи")
    return resolved.strip()


def pick(rows: list[Document], field: str, key: str | None, *, numeric_id: bool = False) -> Document:
    for row in rows:
        if _identity(row[field], numeric_id=numeric_id) == key:
            return row
    raise EditError("Запись уже удалена или недоступна")


def update_fields(row: Document, data: Document, model: type[StateModel] | None = None) -> None:
    previous = row.copy()
    for field, value in data.items():
        if value is None:
            row.pop(field, None)
        elif field not in row or resolve_env_templates(row[field]) != value:
            row[field] = value
    if model is None or row == previous:
        return
    try:
        before = model.model_validate(resolve_env_templates(previous))
        after = model.model_validate(resolve_env_templates(row))
    except ValidationError:
        return  # A later operation can complete an intermediate draft record.
    for name, field_info in model.model_fields.items():
        field = field_info.alias or name
        if field in data and getattr(before, name) == getattr(after, name):
            if field in previous:
                row[field] = previous[field]
            else:
                row.pop(field, None)


def preserve_unchanged_sections(
    original: Document, edited: Document, before: ControlPlaneState, after: ControlPlaneState
) -> Document:
    if before == after:
        return original
    for name, info in ControlPlaneState.model_fields.items():
        if getattr(before, name) == getattr(after, name):
            for key in {name, info.alias or name}:
                if key in original:
                    edited[key] = original[key]
                else:
                    edited.pop(key, None)
    return edited


def rewrite_assignments(raw: Document, removed: set[str], replacement: str | None) -> None:
    if replacement in removed:
        raise EditError("Выберите другое подключение для замены")
    owners = [(profile, "inboundTags") for profile in raw["subscriptionTypes"].values()]
    for client in raw.get("clients", []):
        assignments = client.get("subscriptionInbounds", {})
        owners.extend((assignments, type_id) for type_id in assignments)
    for owner, field in owners:
        tags = owner.get(field)
        if not isinstance(tags, list):
            continue
        normalized = [_identity(tag) for tag in tags]
        if not removed.intersection(normalized):
            continue
        next_tags = []
        seen = set()
        for tag, old in zip(tags, normalized, strict=True):
            new = replacement if old in removed else old
            if new is not None and new not in seen:
                next_tags.append(new if old in removed else tag)
                seen.add(new)
        owner[field] = next_tags


def edit_settings(raw: Document, data: Document) -> None:
    checked(data, {"subscriptionTypes"})
    updates = data.get("subscriptionTypes", {})
    if not isinstance(updates, dict):
        raise EditError("Ожидались настройки типов подписок")
    profiles = raw["subscriptionTypes"]
    if updates.keys() - profiles.keys():
        raise EditError("Тип подписки отсутствует")
    for type_id, patch in updates.items():
        if not isinstance(patch, dict):
            raise EditError("Ожидались настройки типа подписки")
        checked(patch, fields_from(SubscriptionType))
        profile = profiles[type_id]
        title = patch.get("profileTitle")
        if title is not None and not isinstance(title, str):
            raise EditError("Укажите название профиля подписки")
        patch = normalize_subscription_metadata_patch(patch)
        routing = patch.get("routing")
        if routing is not None and (
            not isinstance(routing, str)
            or (routing != resolve_env_templates(profile.get("routing")) and not is_valid_happ_routing(routing))
        ):
            raise EditError("Укажите ссылку Happ с корректной конфигурацией маршрутизации")
        for field in ("profileWebPageUrl", "supportUrl", "subscriptionUserinfo", "happProviderId"):
            value = patch.get(field)
            if value and (not isinstance(value, str) or not value.isascii() or not value.isprintable()):
                raise EditError(f"Поле {field} содержит недопустимые символы для заголовка подписки")
        update_fields(profile, patch, SubscriptionType)


def edit_client(row: Document, data: Document, type_ids: set[str]) -> None:
    checked(data, {"comment", "subscriptionInbounds", "telegramId"})
    update_fields(row, {key: value for key, value in data.items() if key != "subscriptionInbounds"}, ClientRecord)
    if "subscriptionInbounds" not in data:
        return
    updates = data["subscriptionInbounds"]
    if not isinstance(updates, dict):
        raise EditError("Ожидались назначения подключений по типам подписок")
    if updates.keys() - type_ids:
        raise EditError("Тип подписки отсутствует")
    for type_id, tags in updates.items():
        assignments = row.get("subscriptionInbounds", {}).copy()
        update_fields(assignments, {type_id: tags})
        update_fields(row, {"subscriptionInbounds": assignments or None}, ClientRecord)


def edit_configuration(
    original: Document,
    change: ConfigurationOperation,
    *,
    client_id: str,
    subscription_id: str,
    historic: Document | None = None,
) -> tuple[Document, str | None]:
    original = normalize_subscription_types(original)
    historic = normalize_subscription_types(historic) if historic is not None else None
    if change.kind == "restore" and change.clientId is None and historic is not None:
        return historic, None
    proposed, key = _edit(canonical(original), change, client_id, subscription_id, canonical(historic))
    renamed = (change.key, key) if key and change.key and change.key != key else None
    return original_keys(proposed, original, renamed=renamed), key


def _edit(
    raw: Document, change: ConfigurationOperation, client_id: str, subscription_id: str, historic: Document | None
) -> tuple[Document, str | None]:
    key, kind, data = change.key, change.kind, change.data
    if kind == "restore":
        if historic is None:
            raise EditError("Версия отсутствует")
        current = pick(raw.get("clients", []), "id", change.clientId)
        previous = pick(historic.get("clients", []), "id", change.clientId)
        for field in ("comment", "subscriptionInbounds"):
            if field in previous:
                current[field] = deepcopy(previous[field])
            else:
                current.pop(field, None)
        return raw, change.clientId

    if kind == "settings":
        edit_settings(raw, data)
        return raw, None

    if kind in {"client", "delete-client"}:
        rows = raw.setdefault("clients", [])
        if kind == "delete-client":
            rows.remove(pick(rows, "id", key))
            return raw, key
        type_ids = set(raw["subscriptionTypes"])
        if key is None:
            existing = next((row for row in rows if _identity(row["id"]) == client_id), None)
            if existing is not None:
                updated = existing.copy()
                edit_client(updated, data, type_ids)
                if updated == existing and ClientRecord.model_validate(resolve_env_templates(existing)).sub_id:
                    return raw, client_id
                raise EditConflictError("Клиент с этим ID уже существует")
            row: Document = {"id": client_id, "subId": subscription_id}
            rows.append(row)
        else:
            row = pick(rows, "id", key)
        edit_client(row, data, type_ids)
        return raw, _identity(row["id"])

    removed: set[str] = set()
    if kind in {"node", "delete-node"}:
        nodes = raw.setdefault("nodes", [])
        if kind == "delete-node":
            node = pick(nodes, "id", key, numeric_id=True)
            removed = {_identity(item["tag"]) for item in node.get("inbounds", [])}
            nodes.remove(node)
        else:
            checked(
                data,
                {
                    "host",
                    "port",
                    "scheme",
                    "basePath",
                    "label",
                    "apiToken",
                    "xuiFallbackClientEmail",
                    "id",
                },
            )
            if key is None:
                next_id = max((int(_identity(n["id"], numeric_id=True)) for n in nodes), default=0) + 1
                node = {"id": next_id}
                nodes.append(node)
            else:
                node = pick(nodes, "id", key, numeric_id=True)
                if "id" in data and _identity(data["id"], numeric_id=True) != key:
                    raise EditError("ID узла сохраняется при редактировании")
            update_fields(node, data, NodeRecord)
            key = _identity(node["id"], numeric_id=True)
            if sum(_identity(n["id"], numeric_id=True) == key for n in nodes) != 1:
                raise EditError("Этот ID узла уже используется")

    elif kind in {"provider", "delete-provider"}:
        providers = raw.setdefault("externalSubscriptions", [])
        if kind == "delete-provider":
            providers.remove(pick(providers, "name", key))
        else:
            checked(data, {"name", "url", "updateInterval", "inboundFilter"})
            provider: Document = {}
            if key is None:
                providers.append(provider)
            else:
                provider = pick(providers, "name", key)
            update_fields(provider, data, ExternalSubscriptionRecord)
        next_name = _identity(provider.get("name", "")) if kind == "provider" else None
        external = raw.get("externalInbounds", [])
        for entry in external.copy():
            uri = resolve_env_templates(entry["uri"])
            ref = parse_external_subscription_ref(uri)
            if ref and key and ref.name == key:
                if kind == "delete-provider":
                    removed.add(_identity(entry["tag"]))
                    external.remove(entry)
                elif next_name and next_name != key:
                    entry["uri"] = f"@{next_name}:{'~' if ref.is_regex else ''}{ref.query}"
        if kind == "provider":
            key = next_name

    else:
        key, removed = edit_inbound(raw, change)
    if removed:
        rewrite_assignments(raw, removed, change.replacement if kind.startswith("delete-") else key)
    return raw, key


def edit_inbound(raw: Document, change: ConfigurationOperation) -> tuple[str | None, set[str]]:
    data = change.data
    checked(data, {"tag", "label", "critical", "outage", "nodeId", "uri", "xuiInboundId", "xuiFallbackClientEmail"})
    # Only materialize a missing collection when inserting into it.
    groups: dict[int | None, tuple[Document, str]] = {
        int(_identity(n["id"], numeric_id=True)): (n, "inbounds") for n in raw.get("nodes", [])
    }
    groups[None] = (raw, "externalInbounds")
    origin: int | None = None
    old: Document = {}
    if change.key is not None:
        for source, (owner, field) in groups.items():
            rows = owner.get(field, [])
            old = next((i for i in rows if _identity(i["tag"]) == change.key), {})
            if old:
                origin = source
                break
        if not old:
            raise EditError("Подключение отсутствует в каталоге")
        if change.kind == "delete-inbound":
            rows.remove(old)
            return change.key, {change.key}
    elif change.kind == "delete-inbound":
        raise EditError("Укажите подключение")
    target = data.get("nodeId", change.nodeId if change.nodeId is not None else origin)
    if target is not None:
        try:
            target = NODE_ID.validate_python(target)
        except (TypeError, ValueError) as exc:
            raise EditError("Укажите узел") from exc
    if target not in groups:
        raise EditError("Узел не найден")
    owner, field = groups[target]
    destination = owner.setdefault(field, [])
    if not old or origin != target:
        if old:
            rows.remove(old)
        entry = {k: v for k, v in old.items() if k in {"tag", "label", "critical", "outage"}}
        destination.append(entry)
    else:
        entry = old
    model = NodeInboundRecord if target is not None else ExternalInboundRecord
    update_fields(entry, {k: v for k, v in data.items() if k != "nodeId"}, model)
    tag = _identity(entry.get("tag", ""))
    return tag, {change.key} if change.key and tag != change.key else set()


@dataclass(frozen=True)
class Difference:
    path: tuple[str, ...]
    before: Any
    after: Any

    def public(self) -> dict[str, str]:
        return {
            "path": "/".join(self.path),
            "before": display(self.path, self.before),
            "after": display(self.path, self.after),
        }


def display(path: tuple[str, ...], value: Any) -> str:
    if value is None:
        return "—"
    if len(path) == 4 and path[0] == "clients" and path[2] == "subscriptionInbounds":
        return json.dumps(value, ensure_ascii=False)
    if path[-1] in {
        "apiToken",
        "subId",
        "legacySubId",
        "url",
        "routing",
        "basePath",
        "subscriptionUserinfo",
        "profileWebPageUrl",
        "supportUrl",
    }:
        return "••••"
    if path[-1] == "uri" and not str(value).startswith("@"):
        return "••••"
    if path[-1] == "profileTitle" and (isinstance(value, dict) or ENV_TEMPLATE_RE.fullmatch(str(value))):
        return "••••"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


COLLECTION_KEYS = {
    "clients": "id",
    "nodes": "id",
    "inbounds": "tag",
    "externalInbounds": "tag",
    "externalSubscriptions": "name",
}


def differences(old: Document, new: Document) -> list[Difference]:
    left, right = canonical(normalize_subscription_types(old)), canonical(normalize_subscription_types(new))
    changed = _differences(left, right)
    before, after = list(left["subscriptionTypes"]), list(right["subscriptionTypes"])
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
            for k in sorted(left.keys() | right.keys())
            for diff in _differences(left.get(k), right.get(k), (*path, k))
        ]
    key = COLLECTION_KEYS.get(path[-1]) if len(path) == 1 or (len(path) == 3 and path[0] == "nodes") else None
    if key and (isinstance(old, list) or isinstance(new, list)):
        before = {str(row[key]): row for row in old or []}
        after = {str(row[key]): row for row in new or []}
        changed = _differences(before, after, path)
        if before.keys() == after.keys() and list(before) != list(after):
            changed.append(Difference(path, list(before), list(after)))
        return changed
    return [Difference(path, old, new)]


def effective(state: ControlPlaneState) -> dict[str, dict[str, list[str]]]:
    return {
        c.id: {type_id: effective_inbound_tags(state, c, type_id) for type_id in state.subscription_types}
        for c in state.clients
    }


def affected_clients(before: ControlPlaneState, after: ControlPlaneState) -> list[Document]:
    assignments = {(client_id, type_id) for client_id, type_id, _, _ in assignment_effects(before, after)}
    previous_clients = {client.id: client for client in before.clients}
    current_clients = {client.id: client for client in after.clients}
    changed_metadata = {
        type_id
        for type_id in before.subscription_types.keys() & after.subscription_types.keys()
        if subscription_metadata(before, type_id) != subscription_metadata(after, type_id)
    }
    type_ids = dict.fromkeys([*after.subscription_types, *before.subscription_types])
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
            type_id
            for type_id in type_ids
            if (client_id, type_id) in assignments or type_id in changed_metadata or changed_link
        ]
        if profiles:
            result.append({"id": client_id, "profiles": profiles})
    return result


def inbound_value(item: Any) -> Any:
    if isinstance(item, NodeCatalogInbound):
        return item.inbound, item.node.model_dump(exclude={"inbounds"})
    return item


def assignment_effects(before: ControlPlaneState, after: ControlPlaneState) -> list[tuple[str, str, object, object]]:
    def describe(state: ControlPlaneState) -> dict[str, dict[str, list[object]]]:
        sources = {provider.name: provider for provider in state.external_subscriptions}
        catalog = {}
        for tag, inbound in build_inbound_catalog(state).items():
            provider = None
            if isinstance(inbound, ExternalCatalogInbound):
                ref = parse_external_subscription_ref(inbound.inbound.uri)
                provider = sources.get(ref.name) if ref else None
            catalog[tag] = (tag, inbound_value(inbound), provider)
        return {
            client: {profile: [catalog[tag] for tag in tags] for profile, tags in profiles.items()}
            for client, profiles in effective(state).items()
        }

    left, right = describe(before), describe(after)
    # Compare only the types whose effective assignments or selected connections change.
    effects: list[tuple[str, str, object, object]] = []
    for client_id in sorted(left.keys() | right.keys()):
        previous_types, current_types = left.get(client_id, {}), right.get(client_id, {})
        for type_id in sorted(previous_types.keys() | current_types.keys()):
            previous, current = previous_types.get(type_id), current_types.get(type_id)
            if previous != current:
                effects.append((client_id, type_id, previous, current))
    return effects
