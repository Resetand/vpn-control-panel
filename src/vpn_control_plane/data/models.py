from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vpn_control_plane.data.subscription_types import DEFAULT_SUBSCRIPTION_TYPE

EntityId = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")]
SubscriptionCode = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")]
SelectorKind = Literal["slug", "regex"]


class StateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def _flag() -> bool:
    return Field(default=False, exclude_if=lambda flag: not flag)


class InboundFlags(StateModel):
    """What the operator declares independently of monitoring's observations."""

    critical: bool = _flag()
    outage: bool = _flag()


class InboundInfo(InboundFlags):
    id: EntityId
    label: Annotated[str, Field(min_length=1)]


class NodeInboundRecord(InboundInfo):
    xui_inbound_id: Annotated[int, Field(ge=1)] = Field(alias="xuiInboundId")
    xui_fallback_client_email: str | None = Field(default=None, alias="xuiFallbackClientEmail")

    @field_validator("xui_fallback_client_email")
    @classmethod
    def strip_xui_fallback_client_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_nonempty(value, "xui fallback client email")


class NodeInfo(StateModel):
    id: EntityId
    host: Annotated[str, Field(min_length=1)]
    port: Annotated[int, Field(ge=1, le=65535)] | None = None
    base_path: str = Field(default="/", alias="basePath")
    scheme: Literal["http", "https"] = "https"
    label: str | None = None
    xui_fallback_client_email: str | None = Field(default=None, alias="xuiFallbackClientEmail")
    inbounds: list[NodeInboundRecord] = Field(default_factory=list)

    @field_validator("base_path")
    @classmethod
    def normalize_base_path(cls, value: str) -> str:
        value = value.strip() or "/"
        if not value.startswith("/"):
            value = f"/{value}"
        if not value.endswith("/"):
            value = f"{value}/"
        return value

    @field_validator("xui_fallback_client_email")
    @classmethod
    def strip_xui_fallback_client_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_nonempty(value, "xui fallback client email")


class NodeRecord(NodeInfo):
    port: Annotated[int, Field(ge=1, le=65535)]
    api_token: Annotated[str, Field(min_length=1)] = Field(alias="apiToken")

    @field_validator("api_token")
    @classmethod
    def normalize_api_token(cls, value: str) -> str:
        return _strip_nonempty(value, "api token")


class ExternalInboundInfo(InboundInfo):
    uri: Annotated[str, Field(min_length=1)] | None = None
    feed_id: EntityId | None = Field(default=None, alias="feedId")
    selector_kind: SelectorKind | None = Field(default=None, alias="selectorKind")
    selector: Annotated[str, Field(min_length=1)] | None = None


class ExternalInboundRecord(ExternalInboundInfo):
    @model_validator(mode="after")
    def validate_source(self) -> ExternalInboundRecord:
        feed_fields = (self.feed_id, self.selector_kind, self.selector)
        if self.uri is not None and all(field is None for field in feed_fields):
            if self.uri.startswith("@"):
                raise ValueError("external inbound requires a static URI or explicit feed selector")
            return self
        if self.uri is not None or any(field is None for field in feed_fields):
            raise ValueError("external inbound requires a static URI or explicit feed selector")
        if self.selector_kind == "regex" and self.selector is not None:
            try:
                re.compile(self.selector)
            except re.error as exc:
                raise ValueError(f"invalid regex: {exc}") from exc
        return self


class ExternalSubscriptionRecord(StateModel):
    """An upstream subscription feed whose entries can be selected by external inbounds."""

    id: EntityId
    name: Annotated[str, Field(min_length=1)]
    url: Annotated[str, Field(min_length=1)]
    update_interval: Annotated[int, Field(ge=1)] = Field(alias="updateInterval")
    inbound_filter: str | None = Field(default=None, alias="inboundFilter")

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        return _strip_nonempty(value, "subscription name")

    @field_validator("inbound_filter")
    @classmethod
    def validate_inbound_filter(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"invalid inboundFilter regex: {exc}") from exc
        return value


class ClientRecord(StateModel):
    id: EntityId
    xui_email: Annotated[str, Field(min_length=1)] = Field(alias="xuiEmail")
    comment: str = ""
    telegram_id: str | None = Field(default=None, alias="telegramId")
    sub_id: str | None = Field(default=None, alias="subId")
    legacy_sub_id: str | None = Field(default=None, alias="legacySubId")
    subscription_inbounds: dict[EntityId, list[EntityId]] = Field(
        default_factory=dict, alias="subscriptionInbounds", exclude_if=lambda overrides: not overrides
    )

    @field_validator("xui_email", "telegram_id", "sub_id", "legacy_sub_id")
    @classmethod
    def strip_identifier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_nonempty(value, "identifier")

    @field_validator("telegram_id")
    @classmethod
    def canonical_telegram_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.isascii() or not value.isdecimal() or int(value) < 1:
            raise ValueError("Telegram ID must be a positive integer")
        return str(int(value))

    @property
    def effective_sub_id(self) -> str:
        token = self.sub_id or self.legacy_sub_id
        if token is None:
            raise ValueError("client requires a subscription key")
        return token

    @property
    def legacy_subscription_ids(self) -> set[str]:
        return {self.legacy_sub_id} if self.legacy_sub_id is not None else set()


class SubscriptionMetadata(StateModel):
    profile_title: str | None = Field(default=None, alias="profileTitle")
    profile_update_interval: int | None = Field(default=None, alias="profileUpdateInterval")
    profile_web_page_url: str | None = Field(default=None, alias="profileWebPageUrl")
    subscription_userinfo: str | None = Field(default=None, alias="subscriptionUserinfo")
    support_url: str | None = Field(default=None, alias="supportUrl")
    happ_provider_id: str | None = Field(default=None, alias="happProviderId")
    announce: str | None = None
    routing: str | None = None
    routing_enable: bool | None = Field(default=None, alias="routingEnable")


class SubscriptionType(SubscriptionMetadata):
    code: SubscriptionCode
    label: Annotated[str, Field(min_length=1)]
    inbound_ids: list[EntityId] = Field(alias="inboundIds")

    @field_validator("label")
    @classmethod
    def strip_label(cls, value: str) -> str:
        return _strip_nonempty(value, "subscription type label")


class ConfigurationView[Node: NodeInfo, External: ExternalInboundInfo](StateModel):
    nodes: list[Node] = Field(default_factory=list)
    external_inbounds: list[External] = Field(default_factory=list, alias="externalInbounds")
    external_subscriptions: list[ExternalSubscriptionRecord] = Field(
        default_factory=list, alias="externalSubscriptions"
    )
    clients: list[ClientRecord] = Field(default_factory=list)
    subscription_types: dict[EntityId, SubscriptionType] = Field(alias="subscriptionTypes")

    def subscription_id(self, code: str) -> str | None:
        return next((identity for identity, profile in self.subscription_types.items() if profile.code == code), None)


AdminConfiguration = ConfigurationView[NodeInfo, ExternalInboundInfo]
SubscriptionConfiguration = ConfigurationView[NodeRecord, ExternalInboundRecord]


class ControlPlaneState(SubscriptionConfiguration):
    @model_validator(mode="after")
    def validate_references(self) -> ControlPlaneState:
        if self.subscription_id(DEFAULT_SUBSCRIPTION_TYPE) is None:
            raise ValueError("subscriptionTypes must include default")
        _unique([profile.code for profile in self.subscription_types.values()], "subscription code")
        _unique([client.telegram_id for client in self.clients if client.telegram_id is not None], "Telegram ID")
        _unique([client.id for client in self.clients], "client identity")
        _unique([client.xui_email for client in self.clients], "panel identity")
        if any(client.sub_id is None and client.legacy_sub_id is None for client in self.clients):
            raise ValueError("client requires a subscription key")
        _unique([node.id for node in self.nodes], "node identity")

        inbounds = [inbound for node in self.nodes for inbound in node.inbounds] + list(self.external_inbounds)
        _unique([inbound.label for inbound in inbounds], "inbound label")
        known_inbounds = _unique([inbound.id for inbound in inbounds], "inbound identity")
        _unique([feed.name for feed in self.external_subscriptions], "external subscription name")
        known_feeds = _unique([feed.id for feed in self.external_subscriptions], "external subscription identity")
        for inbound in self.external_inbounds:
            if inbound.feed_id is not None and inbound.feed_id not in known_feeds:
                raise ValueError(f"externalInbounds[{inbound.id}].feedId references unknown subscription feed")

        for identity, profile in self.subscription_types.items():
            self._validate_inbound_ids(f"subscriptionTypes[{identity}].inboundIds", profile.inbound_ids, known_inbounds)
        for client in self.clients:
            for identity, inbound_ids in client.subscription_inbounds.items():
                label = f"clients[{client.id}].subscriptionInbounds[{identity}]"
                if identity not in self.subscription_types:
                    raise ValueError(f"{label} references unknown subscription type")
                self._validate_inbound_ids(label, inbound_ids, known_inbounds)
        return self

    @staticmethod
    def _validate_inbound_ids(label: str, inbound_ids: list[str], known_inbounds: set[str]) -> None:
        if len(set(inbound_ids)) != len(inbound_ids):
            raise ValueError(f"{label} contains duplicate inbound identity")
        if not set(inbound_ids) <= known_inbounds:
            raise ValueError(f"{label} references unknown inbound identity")


@dataclass(frozen=True)
class NodeCatalogInbound:
    node: NodeRecord
    inbound: NodeInboundRecord


@dataclass(frozen=True)
class ExternalCatalogInbound:
    inbound: ExternalInboundRecord


CatalogInbound = NodeCatalogInbound | ExternalCatalogInbound


def build_inbound_catalog(state: SubscriptionConfiguration) -> dict[str, CatalogInbound]:
    catalog: dict[str, CatalogInbound] = {}
    for node in state.nodes:
        for inbound in node.inbounds:
            catalog[inbound.id] = NodeCatalogInbound(node=node, inbound=inbound)
    for external in state.external_inbounds:
        catalog[external.id] = ExternalCatalogInbound(inbound=external)
    return catalog


def effective_inbound_ids(
    state: SubscriptionConfiguration | AdminConfiguration, client: ClientRecord, subscription_id: str
) -> list[str]:
    subscription_type = state.subscription_types[subscription_id]
    return list(client.subscription_inbounds.get(subscription_id, subscription_type.inbound_ids))


def subscription_metadata(state: SubscriptionConfiguration, subscription_id: str) -> SubscriptionMetadata:
    subscription_type = state.subscription_types[subscription_id]
    return SubscriptionMetadata.model_validate(
        subscription_type.model_dump(include=set(SubscriptionMetadata.model_fields))
    )


def provisioned_inbound_ids(state: ControlPlaneState, client: ClientRecord) -> list[str]:
    return list(
        dict.fromkeys(
            inbound_id
            for subscription_id in state.subscription_types
            for inbound_id in effective_inbound_ids(state, client, subscription_id)
        )
    )


def _strip_nonempty(value: str, label: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError(f"{label} must not be empty")
    return value


def _unique(values: list[str], subject: str) -> set[str]:
    identities = set(values)
    if len(identities) != len(values):
        raise ValueError(f"duplicate {subject}")
    return identities
