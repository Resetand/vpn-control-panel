from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from pydantic import Field, TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel

from vpn_control_plane.data.configuration import ENV_TEMPLATE_RE, RawConfiguration, same_configuration
from vpn_control_plane.data.files import RevisionFiles
from vpn_control_plane.data.models import ControlPlaneState, NodeInfo, SubscriptionType
from vpn_control_plane.data.revisions import ConfigurationRevision
from vpn_control_plane.data.subscription_types import normalize_subscription_types, resolve_subscription_title
from vpn_control_plane.data.tokens import public_subscription_token

if TYPE_CHECKING:
    from vpn_control_plane.data.legacy_identity import LegacyIdentities, LegacyRestoreIdentities

_NODE_ID: TypeAdapter[int] = TypeAdapter(Annotated[int, Field(ge=1)])
_LIST = TypeAdapter(list[object])
_STRING = TypeAdapter(str)
REVISION_NAME = re.compile(r"([1-9][0-9]*)\.json")


class MigrationError(ValueError):
    pass


@dataclass(frozen=True)
class LegacyRevision:
    raw: RawConfiguration
    revision: ConfigurationRevision
    application: RawConfiguration | None = None


@dataclass(frozen=True)
class LegacyHistory:
    source: Path
    revisions: list[LegacyRevision]
    config_mtime: float


def read_legacy_history(source: Path, *, single_revision: bool = False) -> LegacyHistory:
    source = source / "latest.json" if source.is_dir() else source
    numbered_directory = source.parent if source.name == "latest.json" else source.with_name(f".{source.name}.versions")
    numbered = RevisionFiles(numbered_directory, source)
    embedded = source.with_name(f".{source.name}.history")
    if not single_revision and numbered.history.is_dir() and embedded.is_dir():
        raise MigrationError("both numbered and embedded configuration histories exist")

    with source.open("rb") as stream:
        active = _parse_object(stream.read(), source)
        modified_at = datetime.fromtimestamp(os.fstat(stream.fileno()).st_mtime, UTC)

    revisions: list[LegacyRevision] = []
    if not single_revision and numbered.history.is_dir():
        head = numbered.current_id()
        revisions = _numbered_history(numbered, head or 0)
        if head is not None:
            # The former store recovered the last sealed numbered revision after interruption.
            latest = numbered.path(revisions[-1].revision.id)
            return LegacyHistory(source, revisions, latest.stat().st_mtime)
    elif not single_revision and embedded.is_dir():
        revisions = _embedded_history(embedded, active)

    if not revisions or not same_configuration(revisions[-1].raw, active):
        revision = ConfigurationRevision(
            id=len(revisions) + 1,
            created_at=modified_at,
            actor="Внешнее изменение" if revisions else "Система",
            description="Файл конфигурации изменён вручную" if revisions else "Исходная конфигурация",
        )
        revisions.append(LegacyRevision(active, revision))
    return LegacyHistory(source, revisions, modified_at.timestamp())


def _numbered_history(files: RevisionFiles, head: int) -> list[LegacyRevision]:
    paths = _revision_paths(files.directory)
    if head and (not paths or paths[-1][0] < head):
        raise MigrationError(f"configuration history is missing revision {head}")
    revisions = []
    for expected, (revision_id, path) in enumerate(paths, start=1):
        if revision_id != expected:
            raise MigrationError(f"configuration history is missing revision {expected}")
        metadata = _parse_object(files.metadata_path(revision_id).read_bytes(), files.metadata_path(revision_id))
        raw = _parse_object(path.read_bytes(), path)
        revision = _read_metadata(metadata, revision_id)
        revisions.append(LegacyRevision(raw, revision, _application(files.history, revision)))
    return revisions


def _embedded_history(directory: Path, active: RawConfiguration) -> list[LegacyRevision]:
    revisions = []
    for expected, (revision_id, path) in enumerate(_revision_paths(directory), start=1):
        if revision_id != expected:
            raise MigrationError(f"configuration history is missing revision {expected}")
        revisions.append(_embedded_revision(path, revision_id))
    pending = directory / "pending"
    if pending.is_file():
        candidate = _parse_object(pending.read_bytes(), pending)
        if isinstance(candidate.get("raw"), dict) and same_configuration(candidate["raw"], active):
            revisions.append(_embedded_revision(pending, len(revisions) + 1))
    return revisions


def _revision_paths(directory: Path) -> list[tuple[int, Path]]:
    return sorted(
        (int(match[1]), path)
        for path in directory.iterdir()
        if (match := REVISION_NAME.fullmatch(path.name)) is not None
    )


def _embedded_revision(path: Path, revision_id: int) -> LegacyRevision:
    payload = _parse_object(path.read_bytes(), path)
    raw = payload.get("raw")
    if not isinstance(raw, dict):
        raise MigrationError(f"revision {revision_id}: missing configuration object")
    revision = _read_metadata(payload, revision_id)
    return LegacyRevision(raw, revision, _application(path.parent, revision))


def _read_metadata(payload: RawConfiguration, revision_id: int) -> ConfigurationRevision:
    if type(payload.get("id")) is not int or payload["id"] != revision_id:
        raise MigrationError(f"revision {revision_id}: metadata ID does not match the expected revision")
    if any(not isinstance(payload.get(field), str) for field in ("created_at", "actor", "description")):
        raise MigrationError(f"revision {revision_id}: invalid metadata")
    try:
        created_at = datetime.fromisoformat(payload["created_at"])
    except ValueError:
        raise MigrationError(f"revision {revision_id}: invalid revision creation date") from None
    return ConfigurationRevision(revision_id, created_at, payload["actor"], payload["description"])


def _application(directory: Path, revision: ConfigurationRevision) -> RawConfiguration | None:
    path = directory / f"apply-{revision.id}"
    unverified: RawConfiguration = {"status": "unverified", "results": []}
    try:
        report = _parse_object(path.read_bytes(), path)
    except FileNotFoundError:
        # The old admin published changes before writing the application receipt.
        return unverified if revision.actor == "Владелец" else None
    except (OSError, MigrationError):
        return unverified
    if report.get("status") not in ("complete", "partial", "unverified") or not isinstance(report.get("results"), list):
        return unverified
    return report


def _parse_object(content: bytes, path: Path) -> RawConfiguration:
    try:
        value = json.loads(content)
    except (ValueError, UnicodeError):
        raise MigrationError(f"{path}: expected a JSON object") from None
    if not isinstance(value, dict):
        raise MigrationError(f"{path}: expected a JSON object")
    return value


def normalize_legacy_configuration(
    raw: RawConfiguration,
    environment: Mapping[str, str] | None = None,
    *,
    token_salt: str | None = None,
    identities: LegacyIdentities | LegacyRestoreIdentities | None = None,
    revision_id: int = 1,
) -> RawConfiguration:
    """Resolve and validate one legacy revision, translating its references to UUIDs."""
    from vpn_control_plane.data.legacy_identity import LegacyIdentities, parse_external_subscription_ref

    # Removed monitoring used its own credentials. Drop the obsolete field before resolving templates.
    nodes = raw.get("nodes")
    if isinstance(nodes, list):
        raw = {
            **raw,
            "nodes": [
                {key: value for key, value in node.items() if key != "monitoring"} if isinstance(node, dict) else node
                for node in nodes
            ],
        }
    try:
        resolved = _resolve(raw, os.environ if environment is None else environment)
        assert isinstance(resolved, dict)
        normalized = _legacy_fields(normalize_subscription_types(resolved))
        ids = (identities or LegacyIdentities()).assign(normalized, revision_id)
        subscriptions = ids["subscription"]
        inbounds = ids["inbound"]
        feeds = ids["subscription_feed"]

        for node in normalized["nodes"]:
            node["id"] = ids["node"][str(node["id"])]
            for inbound in node["inbounds"]:
                inbound["id"] = inbounds[inbound.pop("tag")]

        for feed in normalized["externalSubscriptions"]:
            feed["id"] = feeds[feed["name"]]

        for inbound in normalized["externalInbounds"]:
            inbound["id"] = inbounds[inbound.pop("tag")]
            ref = parse_external_subscription_ref(inbound["uri"])
            if ref is not None:
                if ref.name not in feeds:
                    raise MigrationError("external inbound references unknown subscription feed")
                del inbound["uri"]
                inbound.update(feedId=feeds[ref.name], selectorKind=ref.kind, selector=ref.selector)

        normalized["subscriptionTypes"] = {
            subscriptions[code]: _translate_profile(code, profile, inbounds)
            for code, profile in normalized["subscriptionTypes"].items()
        }
        for client in normalized["clients"]:
            _translate_client(client, ids["client"], subscriptions, inbounds)

        state = ControlPlaneState.model_validate(normalized)
    except ValidationError as exc:
        raise MigrationError(_validation_message(exc)) from None

    subscription_keys: dict[str, int] = {}
    for position, client in enumerate(state.clients, start=1):
        primary = client.effective_sub_id
        allowed = {primary} | client.legacy_subscription_ids
        if token_salt:
            allowed.add(public_subscription_token(primary, token_salt))
        for key in sorted(allowed):
            _check_unique(subscription_keys, key, position, "subscription key")
    return state.model_dump(mode="json", by_alias=True, exclude_none=True)


def _translate_profile(code: str, profile: RawConfiguration, inbounds: dict[str, str]) -> RawConfiguration:
    inbound_ids = _legacy_inbound_ids(profile.pop("inboundTags"), inbounds)
    return {**profile, "code": code, "inboundIds": inbound_ids}


def _translate_client(
    client: RawConfiguration, client_ids: dict[str, str], subscriptions: dict[str, str], inbounds: dict[str, str]
) -> None:
    email = client["id"]
    client.update(id=client_ids[email], xuiEmail=email)
    current = client.get("subId")
    legacy = client.get("legacySubId")
    if current is None:
        if legacy is None or legacy == email:
            client["legacySubId"] = email
        else:
            # The old lookup accepted both the panel email and the explicitly configured legacy key.
            client["subId"] = email
    overrides = _object(client.get("subscriptionInbounds", {}), "client subscription overrides")
    if not overrides.keys() <= subscriptions.keys():
        raise MigrationError("client override references unknown subscription type")
    client["subscriptionInbounds"] = {
        subscriptions[code]: _legacy_inbound_ids(tags, inbounds) for code, tags in overrides.items()
    }


def _legacy_inbound_ids(tags: object, inbounds: dict[str, str]) -> list[str]:
    if not isinstance(tags, list):
        raise MigrationError("subscription inbound tags must be a list")
    normalized = [_text(tag, "inbound tag") for tag in tags]
    if not set(normalized) <= inbounds.keys():
        raise MigrationError("subscription references unknown inbound tag")
    return [inbounds[tag] for tag in normalized]


def _legacy_fields(raw: RawConfiguration) -> RawConfiguration:
    raw = _fields(raw)
    raw["nodes"] = _records(raw, "nodes")
    raw["externalInbounds"] = _records(raw, "externalInbounds")
    raw["externalSubscriptions"] = _records(raw, "externalSubscriptions")
    raw["clients"] = _records(raw, "clients")
    raw["subscriptionTypes"] = {
        code: _fields(_object(profile, "subscription type"))
        for code, profile in _object(raw.get("subscriptionTypes"), "subscription types").items()
    }
    known_nodes: dict[str, int] = {}
    known_tags: dict[str, int] = {}
    known_feeds: dict[str, int] = {}
    known_clients: dict[str, int] = {}
    known_accounts: dict[str, int] = {}
    position = 0
    for node_row, node in enumerate(raw["nodes"], start=1):
        node["id"] = _NODE_ID.validate_python(node.get("id"))
        _check_unique(known_nodes, str(node["id"]), node_row, "node identity")
        node["basePath"] = NodeInfo.normalize_base_path(_STRING.validate_python(node.get("basePath", "/")))
        node["scheme"] = _STRING.validate_python(node.get("scheme", "https"))
        node["host"] = _STRING.validate_python(node.get("host"))
        node["port"] = _NODE_ID.validate_python(node.get("port"))
        node["inbounds"] = _records(node, "inbounds")
        for inbound in node["inbounds"]:
            position += 1
            inbound["tag"] = _text(inbound.get("tag"), "inbound tag")
            inbound["label"] = _STRING.validate_python(inbound.get("label"))
            _check_unique(known_tags, inbound["tag"], position, "inbound tag")
            inbound["xuiInboundId"] = _NODE_ID.validate_python(inbound.get("xuiInboundId"))
    for inbound in raw["externalInbounds"]:
        position += 1
        inbound["tag"] = _text(inbound.get("tag"), "inbound tag")
        _check_unique(known_tags, inbound["tag"], position, "inbound tag")
        inbound["label"] = _STRING.validate_python(inbound.get("label"))
        inbound["uri"] = _STRING.validate_python(inbound.get("uri"))
    for feed_row, feed in enumerate(raw["externalSubscriptions"], start=1):
        name = _text(feed.get("name"), "subscription feed name")
        if ":" in name or "@" in name:
            raise MigrationError("legacy subscription name must not contain ':' or '@'")
        feed["name"] = name
        feed["url"] = _STRING.validate_python(feed.get("url"))
        inbound_filter = feed.get("inboundFilter")
        feed["inboundFilter"] = (
            _STRING.validate_python(inbound_filter).strip() or None if inbound_filter is not None else None
        )
        _check_unique(known_feeds, name, feed_row, "external subscription name")
    for client_row, client in enumerate(raw["clients"], start=1):
        email = _text(client.get("id"), "panel identity")
        client["id"] = email
        _check_unique(known_clients, email, client_row, "panel identity")
        for key in ("subId", "legacySubId"):
            if client.get(key) is not None:
                client[key] = _text(client[key], "subscription key")
        account = re.fullmatch(r"[1-9][0-9]*", email)
        inferred_id = email if account else None
        if client.get("telegramId") is not None:
            explicit = _text(client["telegramId"], "Telegram ID")
            if not explicit.isascii() or not explicit.isdecimal() or int(explicit) < 1:
                raise MigrationError(f"client row {client_row}: invalid Telegram ID")
            if str(int(explicit)) != inferred_id:
                raise MigrationError(f"client row {client_row}: explicit Telegram ID conflicts with the old bot lookup")
        client["telegramId"] = inferred_id
        if inferred_id is not None:
            _check_unique(known_accounts, inferred_id, client_row, "Telegram ID")
    for code, profile in raw["subscriptionTypes"].items():
        raw["subscriptionTypes"][code] = _canonical_profile(code, profile)
    return raw


def _canonical_profile(code: str, profile: RawConfiguration) -> RawConfiguration:
    if "inboundTags" not in profile:
        raise MigrationError("subscription profile requires inbound tags")
    tags = [_text(tag, "inbound tag") for tag in _LIST.validate_python(profile.pop("inboundTags"))]
    if "profileTitle" in profile:
        profile["profileTitle"] = resolve_subscription_title(profile["profileTitle"])
    if {"code", "inboundIds"} & profile.keys():
        raise MigrationError("unexpected UUID fields in a legacy subscription profile")
    profile_type = SubscriptionType.model_validate({**profile, "code": code, "inboundIds": []})
    return {
        **profile_type.model_dump(by_alias=True, exclude_none=True, exclude={"code", "inbound_ids"}),
        "inboundTags": tags,
    }


def _fields(raw: RawConfiguration) -> RawConfiguration:
    fields = {to_camel(key): value for key, value in raw.items()}
    if len(fields) != len(raw):
        raise MigrationError("a configuration field was declared more than once")
    return fields


def _object(value: object, subject: str) -> RawConfiguration:
    if not isinstance(value, dict):
        raise MigrationError(f"{subject} must be an object")
    return value


def _records(raw: RawConfiguration, key: str) -> list[RawConfiguration]:
    return [_fields(_object(row, key)) for row in _LIST.validate_python(raw.get(key, []))]


def _text(value: object, subject: str) -> str:
    value = _STRING.validate_python(value).strip()
    if not value:
        raise MigrationError(f"{subject} must not be empty")
    return value


def _resolve(value: object, environment: Mapping[str, str]) -> object:
    if isinstance(value, str) and (match := ENV_TEMPLATE_RE.fullmatch(value)) is not None:
        name = match[1]
        try:
            return environment[name]
        except KeyError:
            raise MigrationError(f"environment variable {name} is not set") from None
    if isinstance(value, list):
        return [_resolve(item, environment) for item in value]
    if isinstance(value, dict):
        return {key: _resolve(item, environment) for key, item in value.items()}
    return value


def _check_unique(index: dict[str, int], value: str, row: int, subject: str) -> None:
    previous = index.setdefault(value, row)
    if previous != row:
        raise MigrationError(f"rows {previous} and {row}: duplicate {subject}")


def _validation_message(error: ValidationError) -> str:
    problems = []
    for item in error.errors(include_input=False, include_context=False, include_url=False):
        location = item["loc"]
        section = (
            location[0]
            if location
            and location[0]
            in {
                "nodes",
                "externalInbounds",
                "external_inbounds",
                "externalSubscriptions",
                "external_subscriptions",
                "clients",
                "subscriptionTypes",
                "subscription_types",
            }
            else "configuration"
        )
        row = f" row {location[1] + 1}" if len(location) >= 2 and isinstance(location[1], int) else ""
        reason = item["type"]
        if reason == "value_error":
            for rule in (
                "duplicate inbound identity",
                "duplicate inbound label",
                "duplicate external subscription name",
                "references unknown subscription",
                "references unknown inbound identity",
                "invalid regex",
                "must include default",
            ):
                if rule in item["msg"]:
                    reason = rule
                    break
        problems.append(f"{section}{row}: {reason}")
    return "; ".join(dict.fromkeys(problems))
