from __future__ import annotations

import json
from collections import defaultdict

from vpn_control_plane.data.configuration import RawConfiguration
from vpn_control_plane.data.legacy import MigrationError
from vpn_control_plane.data.models import parse_external_subscription_ref

Signature = tuple[str | int | None, ...]
Signatures = dict[str, Signature]
_MATCHABLE_RENAMES = {"provider", "inbound", "subscription"}


class LegacyIdentities:
    """Track continuity where the pre-SQLite snapshots only supply natural keys."""

    def __init__(self) -> None:
        self._previous: dict[str, Signatures] = {}
        self._seen: dict[str, Signatures] = defaultdict(dict)

    def match(self, raw: RawConfiguration) -> dict[str, dict[str, str]]:
        current = _signatures(raw)
        renames: dict[str, dict[str, str]] = {}
        for table, signatures in current.items():
            previous = self._previous.get(table, {})
            if table == "inbound" and "provider" in renames:
                # A reference follows the feed rename while matching its own inbound tag.
                signatures = _previous_feed_references(signatures, renames["provider"])
            matches = _match_renames(table, previous, signatures)
            if matches:
                renames[table] = matches
            for key in signatures.keys() - previous.keys() - matches.keys():
                old = self._seen[table].get(key)
                if old is not None and old != signatures[key]:
                    raise MigrationError(f"{table} identity was reused with a different definition after deletion")
            self._seen[table].update(current[table])
        self._previous = current
        return renames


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
        "provider": feeds,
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
    selector = "regex" if ref.is_regex else "slug"
    return ("feed", ref.name, selector, ref.query)


def _previous_feed_references(signatures: Signatures, renamed_feeds: dict[str, str]) -> Signatures:
    normalized = signatures.copy()
    for tag, signature in signatures.items():
        kind, name, *selector = signature
        if kind == "feed" and isinstance(name, str) and name in renamed_feeds:
            normalized[tag] = (kind, renamed_feeds[name], *selector)
    return normalized
