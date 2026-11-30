from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5

from vpn_control_plane.data.configuration import RawConfiguration
from vpn_control_plane.data.legacy import MigrationError

if TYPE_CHECKING:
    from vpn_control_plane.data.models import ControlPlaneState
    from vpn_control_plane.data.revisions import RecordKind

_IMPORT_NAMESPACE = uuid5(NAMESPACE_URL, "vpn-control-plane/import/v1")
_MATCHABLE_RENAMES = {"subscription_feed", "inbound", "subscription"}

Signature = tuple[str | int | None, ...]
Signatures = dict[str, Signature]


def legacy_entity_id(table: str, key: str | int, revision_id: int = 1) -> str:
    """Use the same import IDs as SQLite v1."""
    revision_namespace = uuid5(_IMPORT_NAMESPACE, str(revision_id))
    return str(uuid5(revision_namespace, f"{table}:{key}"))


class LegacyIdentities:
    """Carry an ID through consecutive legacy snapshots while its record exists."""

    def __init__(self) -> None:
        self._previous: dict[str, Signatures] = {}
        self._ids: dict[str, dict[str, str]] = {}

    def assign(self, raw: RawConfiguration, revision_id: int) -> dict[str, dict[str, str]]:
        current = _signatures(raw)
        ids: dict[str, dict[str, str]] = {}
        renamed_feeds: dict[str, str] = {}
        for table, signatures in current.items():
            previous = self._previous.get(table, {})
            lookup = _previous_feed_references(signatures, renamed_feeds) if table == "inbound" else signatures
            renames = _match_renames(table, previous, lookup)
            if table == "subscription_feed":
                renamed_feeds = renames
            prior_ids = self._ids.get(table, {})
            ids[table] = {
                key: prior_ids.get(renames.get(key, key)) or legacy_entity_id(table, key, revision_id)
                for key in signatures
            }
        self._previous = current
        self._ids = ids
        return ids


@dataclass(frozen=True)
class _RestoreKeys:
    primary: Signature
    secondary: Signature | None = None


class LegacyRestoreIdentities:
    """Match a standalone legacy backup against the database being restored."""

    def __init__(self, state: ControlPlaneState | None, origins: Mapping[tuple[RecordKind, str], int]) -> None:
        self._state = state
        self._origins = origins

    def assign(self, raw: RawConfiguration, revision_id: int) -> dict[str, dict[str, str]]:
        state = self._state
        if state is None:
            return LegacyIdentities().assign(raw, revision_id)

        nodes = self._match(
            "node",
            "node",
            {
                str(node["id"]): _RestoreKeys((node["scheme"], node["host"], node["port"], node["basePath"]))
                for node in raw["nodes"]
            },
            {node.id: _RestoreKeys((node.scheme, node.host, node.port, node.base_path)) for node in state.nodes},
            revision_id,
        )
        feeds = self._match(
            "subscription_feed",
            "provider",
            {
                feed["name"]: _RestoreKeys((feed["name"],), (feed["url"], feed.get("inboundFilter")))
                for feed in raw["externalSubscriptions"]
            },
            {
                feed.id: _RestoreKeys((feed.name,), (feed.url, feed.inbound_filter))
                for feed in state.external_subscriptions
            },
            revision_id,
        )
        return {
            "node": nodes,
            "subscription_feed": feeds,
            "inbound": self._match(
                "inbound", "inbound", _legacy_inbound_keys(raw, nodes, feeds), _current_inbound_keys(state), revision_id
            ),
            "client": self._match(
                "client",
                "client",
                {client["id"]: _RestoreKeys((client["id"],)) for client in raw["clients"]},
                {client.id: _RestoreKeys((client.xui_email,)) for client in state.clients},
                revision_id,
            ),
            "subscription": self._match(
                "subscription",
                "subscription",
                {code: _RestoreKeys((code,)) for code in raw["subscriptionTypes"]},
                {identity: _RestoreKeys((profile.code,)) for identity, profile in state.subscription_types.items()},
                revision_id,
            ),
        }

    def _match(
        self,
        table: str,
        kind: RecordKind,
        incoming: dict[str, _RestoreKeys],
        current: dict[str, _RestoreKeys],
        revision_id: int,
    ) -> dict[str, str]:
        # An imported UUID is stronger evidence than editable display fields.
        origins = {origin for identity in current if (origin := self._origins.get((kind, identity))) is not None}
        matched: dict[str, str] = {}
        for key in incoming:
            candidates = {legacy_entity_id(table, key, origin) for origin in origins} & current.keys()
            matched.update(_one_match(kind, key, candidates))
        for field in ("primary", "secondary"):
            available = current.keys() - matched.values()
            index: dict[Signature, set[str]] = defaultdict(set)
            for identity in available:
                keys = current[identity]
                signature = keys.primary if field == "primary" else keys.secondary
                if signature is not None:
                    index[signature].add(identity)
            for key in incoming.keys() - matched.keys():
                keys = incoming[key]
                signature = keys.primary if field == "primary" else keys.secondary
                if signature is not None:
                    matched.update(_one_match(kind, key, index[signature]))
            if len(set(matched.values())) != len(matched):
                raise MigrationError(f"ambiguous {kind} identity in legacy backup: multiple rows match the same record")
        return {key: matched.get(key) or legacy_entity_id(table, key, revision_id) for key in incoming}


def _one_match(kind: RecordKind, key: str, candidates: set[str]) -> dict[str, str]:
    if len(candidates) > 1:
        raise MigrationError(f"ambiguous {kind} identity in legacy backup ({len(candidates)} matching records)")
    return {key: next(iter(candidates))} if candidates else {}


def _legacy_inbound_keys(
    raw: RawConfiguration, nodes: dict[str, str], feeds: dict[str, str]
) -> dict[str, _RestoreKeys]:
    keys: dict[str, _RestoreKeys] = {
        inbound["tag"]: _RestoreKeys((inbound["label"],), ("node", nodes[str(node["id"])], inbound["xuiInboundId"]))
        for node in raw["nodes"]
        for inbound in node["inbounds"]
    }
    for inbound in raw["externalInbounds"]:
        ref = parse_external_subscription_ref(inbound["uri"])
        source: Signature = (
            ("static", inbound["uri"]) if ref is None else ("feed", feeds.get(ref.name), ref.kind, ref.selector)
        )
        keys[inbound["tag"]] = _RestoreKeys((inbound["label"],), source)
    return keys


def _current_inbound_keys(state: ControlPlaneState) -> dict[str, _RestoreKeys]:
    keys = {
        inbound.id: _RestoreKeys((inbound.label,), ("node", node.id, inbound.xui_inbound_id))
        for node in state.nodes
        for inbound in node.inbounds
    }
    for inbound in state.external_inbounds:
        source: Signature = (
            ("static", inbound.uri)
            if inbound.feed_id is None
            else ("feed", inbound.feed_id, inbound.selector_kind, inbound.selector)
        )
        keys[inbound.id] = _RestoreKeys((inbound.label,), source)
    return keys


def _match_renames(table: str, previous: Signatures, current: Signatures) -> dict[str, str]:
    old_names = _names_by_signature(previous, previous.keys() - current.keys())
    new_names = _names_by_signature(current, current.keys() - previous.keys())
    renames = {}
    for signature in old_names.keys() & new_names.keys():
        removed, added = old_names[signature], new_names[signature]
        if table not in _MATCHABLE_RENAMES or len(removed) != 1 or len(added) != 1:
            raise MigrationError(f"ambiguous {table} identity change ({len(removed)} removed, {len(added)} added)")
        renames[added[0]] = removed[0]
    return renames


def _names_by_signature(values: Signatures, names: set[str]) -> dict[Signature, list[str]]:
    indexed: dict[Signature, list[str]] = defaultdict(list)
    for name in names:
        indexed[values[name]].append(name)
    return indexed


def _signatures(raw: RawConfiguration) -> dict[str, Signatures]:
    feeds: Signatures = {row["name"]: (row["url"], row.get("inboundFilter")) for row in raw["externalSubscriptions"]}
    inbounds: Signatures = {
        row["tag"]: ("node", node["id"], row["xuiInboundId"]) for node in raw["nodes"] for row in node["inbounds"]
    }
    inbounds.update({row["tag"]: _external_signature(row["uri"]) for row in raw["externalInbounds"]})
    return {
        "subscription_feed": feeds,
        "inbound": inbounds,
        "node": {str(row["id"]): (row["scheme"], row["host"], row["port"], row["basePath"]) for row in raw["nodes"]},
        "client": {row["id"]: (row.get("subId") or row["id"],) for row in raw["clients"]},
        "subscription": {
            code: (json.dumps(profile, sort_keys=True),) for code, profile in raw["subscriptionTypes"].items()
        },
    }


def _external_signature(uri: str) -> Signature:
    ref = parse_external_subscription_ref(uri)
    if ref is None:
        return ("static", uri)
    return ("feed", ref.name, ref.kind, ref.selector)


def _previous_feed_references(signatures: Signatures, renamed_feeds: dict[str, str]) -> Signatures:
    normalized = signatures.copy()
    for tag, signature in signatures.items():
        kind, name, *selector = signature
        if kind == "feed" and isinstance(name, str) and name in renamed_feeds:
            normalized[tag] = (kind, renamed_feeds[name], *selector)
    return normalized


@dataclass(frozen=True)
class LegacyFeedReference:
    name: str
    kind: str
    selector: str


def parse_external_subscription_ref(uri: str) -> LegacyFeedReference | None:
    if not uri.startswith("@"):
        return None
    name, separator, selector = uri[1:].partition(":")
    if not separator or not name or not selector or selector == "~":
        raise MigrationError("invalid legacy external subscription reference")
    if selector.startswith("~"):
        return LegacyFeedReference(name, "regex", selector[1:])
    return LegacyFeedReference(name, "slug", selector)
