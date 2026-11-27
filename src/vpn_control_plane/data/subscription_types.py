from __future__ import annotations

import base64
from contextlib import suppress
from copy import deepcopy
from typing import Any

from pydantic.alias_generators import to_camel

from vpn_control_plane.data.configuration import ENV_TEMPLATE_RE, RawConfiguration

DEFAULT_SUBSCRIPTION_TYPE = "default"
ABROAD_SUBSCRIPTION_TYPE = "abroad"
_ABROAD_TITLE_SOURCE = "abroadSuffixFor"


def normalize_subscription_types(raw: RawConfiguration) -> RawConfiguration:
    """Project legacy configuration into independent types without resolving its environment references."""
    normalized = deepcopy(raw)
    metadata = normalized.get("subscription", {})
    if not isinstance(metadata, dict) or {"label", "inboundTags", "inbound_tags"} & metadata.keys():
        # Leave invalid legacy fields to model validation rather than silently converting them.
        return normalized
    normalized.pop("subscription", None)

    types_key = "subscriptionTypes" if "subscriptionTypes" in normalized else "subscription_types"
    if types_key in normalized:
        types = normalized[types_key]
        if isinstance(types, dict) and metadata:
            for profile in types.values():
                if isinstance(profile, dict):
                    _copy_legacy_metadata(profile, metadata)
        return normalized

    default_tags = _pop_field(normalized, "defaultClientInboundTags", "default_client_inbound_tags", [])
    abroad_tags = _pop_field(normalized, "defaultClientAbroadInboundTags", "default_client_abroad_inbound_tags")
    default: dict[str, Any] = {**metadata, "label": "Основная", "inboundTags": default_tags}
    abroad: dict[str, Any] = {
        **deepcopy(metadata),
        "label": "Abroad",
        "inboundTags": deepcopy(default_tags) if abroad_tags is None else abroad_tags,
    }
    for key in ("profileTitle", "profile_title", "routing", "routingEnable", "routing_enable"):
        abroad.pop(key, None)
    abroad["routingEnable"] = False
    normalized["subscriptionTypes"] = {
        DEFAULT_SUBSCRIPTION_TYPE: default,
        ABROAD_SUBSCRIPTION_TYPE: abroad,
    }

    title = default.get("profileTitle", default.get("profile_title"))
    if isinstance(title, str) and ENV_TEMPLATE_RE.fullmatch(title):
        # Apply the historical suffix when the environment value is read, without storing that value.
        abroad["profileTitle"] = {_ABROAD_TITLE_SOURCE: title}
    elif title is None or isinstance(title, str):
        abroad["profileTitle"] = _legacy_abroad_title(title)

    clients = normalized.get("clients")
    if isinstance(clients, list):
        for client in clients:
            if isinstance(client, dict):
                _normalize_client(client)
    return normalized


def normalize_subscription_metadata_patch(patch: RawConfiguration) -> RawConfiguration:
    if "routing" in patch and patch["routing"] in (None, ""):
        return {**patch, "routing": None, "routingEnable": None}
    return patch


def _copy_legacy_metadata(profile: dict[str, Any], metadata: dict[str, Any]) -> None:
    explicit = {to_camel(key) for key in profile}
    for key, value in metadata.items():
        if to_camel(key) not in explicit:
            profile[key] = deepcopy(value)


def resolve_subscription_title(value: Any) -> Any:
    if isinstance(value, dict) and value.keys() == {_ABROAD_TITLE_SOURCE}:
        source = value[_ABROAD_TITLE_SOURCE]
        if isinstance(source, str):
            return _legacy_abroad_title(source)
    return value


def _legacy_abroad_title(value: str | None) -> str:
    if value and value.startswith("base64:"):
        with suppress(ValueError):
            value = base64.b64decode(value.removeprefix("base64:"), validate=True).decode("utf-8")
    return f"{value} (Abroad)" if value else "Abroad"


def _normalize_client(raw: dict[str, Any]) -> None:
    if "subscriptionInbounds" in raw or "subscription_inbounds" in raw:
        return
    default_tags = _pop_field(raw, "inboundTags", "inbound_tags")
    abroad_tags = _pop_field(raw, "abroadInboundTags", "abroad_inbound_tags")
    overrides = {
        type_id: tags
        for type_id, tags in ((DEFAULT_SUBSCRIPTION_TYPE, default_tags), (ABROAD_SUBSCRIPTION_TYPE, abroad_tags))
        if tags is not None
    }
    if overrides:
        raw["subscriptionInbounds"] = overrides


def _pop_field(raw: dict[str, Any], alias: str, name: str, default: Any = None) -> Any:
    return raw.pop(alias if alias in raw else name, default)
