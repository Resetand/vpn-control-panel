from __future__ import annotations

import base64
import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from vpn_control_plane.data.models import (
    AdminConfiguration,
    ClientRecord,
    ControlPlaneState,
    ExternalInboundInfo,
    ExternalInboundRecord,
    ExternalSubscriptionRecord,
    NodeInboundRecord,
    NodeInfo,
    NodeRecord,
    SubscriptionConfiguration,
    SubscriptionMetadata,
    SubscriptionType,
)
from vpn_control_plane.data.secrets import Cipher
from vpn_control_plane.data.subscription_types import DEFAULT_SUBSCRIPTION_TYPE
from vpn_control_plane.data.tokens import public_subscription_token

Value = str | int | bytes | None
Row = dict[str, Value]
Rows = dict[str, list[Row]]
Key = tuple[Value, ...]
SnapshotRows = dict[str, list[dict[str, str | int | None]]]
AdminScreen = Literal["clients", "client", "catalog", "subscription", "history"]

# Parents precede their children. The keys also specify the order in a portable snapshot.
_TABLE_KEYS = {
    "subscription": ("id",),
    "client": ("id",),
    "client_subscription_key": ("fingerprint",),
    "node": ("id",),
    "subscription_feed": ("id",),
    "inbound": ("id",),
    "node_inbound": ("id",),
    "external_inbound": ("id",),
    "inbound_list": ("id",),
    "inbound_list_item": ("list_id", "inbound_id"),
}
_PROTECTED_PROFILE_FIELDS = {"profile_web_page_url", "support_url", "routing", "subscription_userinfo"}
_BLOB_COLUMNS = {
    "fingerprint",
    "current_ciphertext",
    "legacy_ciphertext",
    "api_token_ciphertext",
    "base_path_ciphertext",
    "url_ciphertext",
    "static_uri_ciphertext",
    *{f"{name}_ciphertext" for name in _PROTECTED_PROFILE_FIELDS},
}

_CLIENT_SELECT = """
    SELECT c.*, current.current_ciphertext, legacy.legacy_ciphertext
    FROM client c
    JOIN client_subscription_key current ON current.client_id = c.id AND current.is_current = 1
    LEFT JOIN client_subscription_key legacy ON legacy.client_id = c.id AND legacy.is_legacy = 1
"""
_EFFECTIVE_LIST_ID = """
    coalesce(
        (SELECT id FROM inbound_list WHERE subscription_id = s.id AND client_id = :client_id),
        (SELECT id FROM inbound_list WHERE subscription_id = s.id AND client_id IS NULL)
    )
"""


@dataclass(frozen=True)
class InboundInfo:
    id: str
    label: str
    critical: bool
    outage: bool
    node_id: str | None
    node_host: str | None
    xui_inbound_id: int | None
    feed_id: str | None
    feed_name: str | None


def create_schema(db: sqlite3.Connection) -> None:
    execute_schema(db, Path(__file__).with_name("schema.sql"))


def execute_schema(db: sqlite3.Connection, path: Path) -> None:
    """Keep schema changes inside the caller's transaction, including multi-line statements."""
    statement = ""
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError("incomplete configuration schema statement")


def _table_rows(db: sqlite3.Connection, table: str) -> sqlite3.Cursor:
    order = ", ".join(_TABLE_KEYS[table])
    return db.execute(f"SELECT * FROM {table} ORDER BY {order}")


def export_rows(db: sqlite3.Connection) -> SnapshotRows:
    """Return the complete configuration, with encrypted SQLite blobs encoded for JSON."""
    return {
        table: [
            {
                name: base64.b64encode(value).decode("ascii") if isinstance(value, bytes) else value
                for name, value in dict(row).items()
            }
            for row in _table_rows(db, table)
        ]
        for table in _TABLE_KEYS
    }


def import_rows(db: sqlite3.Connection, snapshot: SnapshotRows) -> None:
    """Restore a snapshot's IDs and ciphertext without rewriting identical rows."""
    if not isinstance(snapshot, dict) or snapshot.keys() != _TABLE_KEYS.keys():
        raise ValueError("invalid configuration snapshot tables")

    current: Rows = {}
    restored: Rows = {}
    for table in _TABLE_KEYS:
        query = _table_rows(db, table)
        columns = {column[0] for column in query.description}
        current[table] = [dict(row) for row in query]
        restored[table] = []
        if not isinstance(snapshot[table], list):
            raise ValueError(f"invalid configuration snapshot rows for {table}")
        for row in snapshot[table]:
            if not isinstance(row, dict) or row.keys() != columns:
                raise ValueError(f"invalid configuration snapshot columns for {table}")
            decoded: Row = {}
            for name, value in row.items():
                if value is not None and name in _BLOB_COLUMNS:
                    if not isinstance(value, str):
                        raise ValueError(f"invalid configuration snapshot ciphertext for {table}.{name}")
                    decoded[name] = base64.b64decode(value, validate=True)
                elif value is None or type(value) in (str, int):
                    decoded[name] = value
                else:
                    raise ValueError(f"invalid configuration snapshot value for {table}.{name}")
            restored[table].append(decoded)
    _write_rows(db, current, restored)
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("invalid configuration snapshot references")


def write_state(
    db: sqlite3.Connection,
    state: ControlPlaneState,
    cipher: Cipher,
    token_salt: str | None,
) -> None:
    """Update the relational configuration inside the caller's transaction."""
    current: Rows = {table: [dict(row) for row in _table_rows(db, table)] for table in _TABLE_KEYS}
    writer = _StateRows(current, cipher)
    writer.write_catalog(state)
    writer.write_subscriptions(state)
    writer.write_clients(state, token_salt)
    _write_rows(db, current, writer.rows)


def _row_key(table: str, row: Row) -> Key:
    return tuple(row[column] for column in _TABLE_KEYS[table])


def _write_rows(db: sqlite3.Connection, current: Rows, desired: Rows) -> None:
    removed: dict[str, list[Key]] = {}
    changed: Rows = {}
    for table in _TABLE_KEYS:
        previous = {_row_key(table, row): row for row in current[table]}
        incoming = {_row_key(table, row): row for row in desired[table]}
        if len(incoming) != len(desired[table]):
            raise ValueError(f"duplicate configuration identity in {table}")
        removed[table] = [key for key, row in previous.items() if incoming.get(key) != row]
        changed[table] = [row for key, row in incoming.items() if previous.get(key) != row]

    # Release changed unique keys first, including swapped labels and list positions.
    # Deferred foreign keys allow an unchanged child to keep the same parent UUID.
    for table, keys in reversed(_TABLE_KEYS.items()):
        where = " AND ".join(f"{key} = ?" for key in keys)
        db.executemany(f"DELETE FROM {table} WHERE {where}", removed[table])

    for table, rows in changed.items():
        if rows:
            columns = tuple(rows[0])
            fields = ", ".join(columns)
            placeholders = ", ".join("?" for _ in columns)
            db.executemany(
                f"INSERT INTO {table} ({fields}) VALUES ({placeholders})",
                (tuple(row[column] for column in columns) for row in rows),
            )
    _require_complete_configuration(db)


def _require_complete_configuration(db: sqlite3.Connection) -> None:
    if db.execute("SELECT 1 FROM subscription WHERE code = ?", (DEFAULT_SUBSCRIPTION_TYPE,)).fetchone() is None:
        raise ValueError("configuration requires the default subscription type")
    if (
        db.execute(
            """
        SELECT 1 FROM subscription s
        WHERE NOT EXISTS (SELECT 1 FROM inbound_list WHERE subscription_id = s.id AND client_id IS NULL)
        LIMIT 1
        """
        ).fetchone()
        is not None
    ):
        raise ValueError("subscription type requires a common inbound list")
    if (
        db.execute(
            """
        SELECT 1 FROM inbound i
        LEFT JOIN node_inbound n ON n.id = i.id
        LEFT JOIN external_inbound e ON e.id = i.id
        WHERE (n.id IS NULL) = (e.id IS NULL)
        LIMIT 1
        """
        ).fetchone()
        is not None
    ):
        raise ValueError("inbound requires exactly one source")
    if (
        db.execute(
            """
        SELECT 1 FROM client c WHERE NOT EXISTS (
            SELECT 1 FROM client_subscription_key WHERE client_id = c.id AND is_current = 1
        )
        LIMIT 1
        """
        ).fetchone()
        is not None
    ):
        raise ValueError("client requires a current subscription key")


class _StateRows:
    def __init__(self, current: Rows, cipher: Cipher) -> None:
        self.rows: Rows = {table: [] for table in _TABLE_KEYS}
        self._current = {table: {_row_key(table, row): row for row in rows} for table, rows in current.items()}
        self._lists = {
            (row["subscription_id"], row["client_id"]): cast(str, row["id"]) for row in current["inbound_list"]
        }
        self._cipher = cipher

    def _protect(self, table: str, key: Value, field: str, value: str | None) -> bytes | None:
        if value is None:
            return None
        previous = self._current[table].get((key,), {}).get(field)
        if isinstance(previous, bytes) and self._cipher.decrypt(previous) == value:
            return previous
        return self._cipher.encrypt(value)

    def write_catalog(self, state: ControlPlaneState) -> None:
        for position, feed in enumerate(state.external_subscriptions):
            feed_id = feed.id
            self.rows["subscription_feed"].append(
                {
                    "id": feed_id,
                    "name": feed.name,
                    "url_ciphertext": self._protect("subscription_feed", feed_id, "url_ciphertext", feed.url),
                    "update_interval": feed.update_interval,
                    "inbound_filter": feed.inbound_filter,
                    "display_order": position,
                }
            )

        for position, node in enumerate(state.nodes):
            node_id = node.id
            self.rows["node"].append(
                {
                    "id": node_id,
                    "host": node.host,
                    "port": node.port,
                    "base_path_ciphertext": self._protect("node", node_id, "base_path_ciphertext", node.base_path),
                    "api_token_ciphertext": self._protect("node", node_id, "api_token_ciphertext", node.api_token),
                    "scheme": node.scheme,
                    "label": node.label,
                    "xui_fallback_client_email": node.xui_fallback_client_email,
                    "display_order": position,
                }
            )
            for inbound_position, inbound in enumerate(node.inbounds):
                self._write_inbound(inbound)
                self.rows["node_inbound"].append(
                    {
                        "id": inbound.id,
                        "node_id": node_id,
                        "xui_inbound_id": inbound.xui_inbound_id,
                        "xui_fallback_client_email": inbound.xui_fallback_client_email,
                        "display_order": inbound_position,
                    }
                )

        for position, external in enumerate(state.external_inbounds):
            self._write_inbound(external)
            self.rows["external_inbound"].append(
                {
                    "id": external.id,
                    "static_uri_ciphertext": self._protect(
                        "external_inbound", external.id, "static_uri_ciphertext", external.uri
                    ),
                    "feed_id": external.feed_id,
                    "selector_kind": external.selector_kind,
                    "selector": external.selector,
                    "display_order": position,
                }
            )

    def _write_inbound(self, inbound: NodeInboundRecord | ExternalInboundRecord) -> None:
        self.rows["inbound"].append(
            {
                "id": inbound.id,
                "label": inbound.label,
                "critical": inbound.critical,
                "outage": inbound.outage,
            }
        )

    def write_subscriptions(self, state: ControlPlaneState) -> None:
        for position, (subscription_id, profile) in enumerate(state.subscription_types.items()):
            fields = profile.model_dump(include=set(SubscriptionMetadata.model_fields))
            for name in _PROTECTED_PROFILE_FIELDS:
                column = f"{name}_ciphertext"
                fields[column] = self._protect("subscription", subscription_id, column, fields.pop(name))
            self.rows["subscription"].append(
                {
                    "id": subscription_id,
                    "code": profile.code,
                    "label": profile.label,
                    "display_order": position,
                    **fields,
                }
            )
            self._write_list(subscription_id, None, profile.inbound_ids)

    def write_clients(self, state: ControlPlaneState, token_salt: str | None) -> None:
        for position, client in enumerate(state.clients):
            client_id = client.id
            self.rows["client"].append(
                {
                    "id": client_id,
                    "xui_email": client.xui_email,
                    "telegram_id": client.telegram_id,
                    "comment": client.comment,
                    "display_order": position,
                }
            )
            self._write_keys(client_id, client, token_salt)
            for subscription_id, inbound_ids in client.subscription_inbounds.items():
                self._write_list(subscription_id, client_id, inbound_ids)

    def _write_keys(self, client_id: str, client: ClientRecord, salt: str | None) -> None:
        current = client.effective_sub_id
        public = public_subscription_token(current, salt)
        roles: dict[str, set[str]] = {current: {"current"}}
        for legacy in client.legacy_subscription_ids:
            roles.setdefault(legacy, set()).add("legacy")
        if salt or public == current:
            roles.setdefault(public, set()).add("public")
        for token, token_roles in roles.items():
            fingerprint = self._cipher.fingerprint(token)
            self.rows["client_subscription_key"].append(
                {
                    "fingerprint": fingerprint,
                    "client_id": client_id,
                    "is_current": "current" in token_roles,
                    "is_legacy": "legacy" in token_roles,
                    "is_public": "public" in token_roles,
                    "current_ciphertext": self._protect(
                        "client_subscription_key",
                        fingerprint,
                        "current_ciphertext",
                        client.sub_id if "current" in token_roles else None,
                    ),
                    "legacy_ciphertext": self._protect(
                        "client_subscription_key",
                        fingerprint,
                        "legacy_ciphertext",
                        client.legacy_sub_id if "legacy" in token_roles else None,
                    ),
                }
            )

    def _write_list(self, subscription_id: str, client_id: str | None, inbound_ids: list[str]) -> None:
        list_id = self._lists.get((subscription_id, client_id))
        if list_id is None:
            list_id = str(uuid4())
        self.rows["inbound_list"].append(
            {
                "id": list_id,
                "subscription_id": subscription_id,
                "client_id": client_id,
            }
        )
        self.rows["inbound_list_item"].extend(
            {"list_id": list_id, "inbound_id": inbound_id, "position": position}
            for position, inbound_id in enumerate(inbound_ids)
        )


def read_state(db: sqlite3.Connection, cipher: Cipher) -> ControlPlaneState:
    """Reconstruct a complete domain configuration from the current relational rows."""
    assignments = _read_assignments(db)
    profiles = {
        row["id"]: _profile(row, assignments[None][row["id"]], cipher)
        for row in db.execute("SELECT * FROM subscription ORDER BY display_order, id")
    }
    inbounds = list(db.execute("SELECT * FROM v_inbound ORDER BY display_order, id"))
    return ControlPlaneState(
        subscriptionTypes=profiles,
        nodes=_nodes(db.execute("SELECT * FROM node ORDER BY display_order, id"), inbounds, cipher),
        externalInbounds=_external_inbounds(inbounds, cipher),
        externalSubscriptions=list(read_feeds(db, cipher).values()),
        clients=_clients(db, assignments, cipher),
    )


def read_nodes(db: sqlite3.Connection, cipher: Cipher) -> list[NodeRecord]:
    inbounds = list(
        db.execute(
            """
        SELECT i.*, n.node_id, n.xui_inbound_id, n.xui_fallback_client_email
        FROM node_inbound n JOIN inbound i ON i.id = n.id
        ORDER BY n.display_order, n.id
        """
        )
    )
    return _nodes(db.execute("SELECT * FROM node ORDER BY display_order, id"), inbounds, cipher)


def read_feeds(
    db: sqlite3.Connection, cipher: Cipher, *, feed_id: str | None = None
) -> dict[str, ExternalSubscriptionRecord]:
    rows = (
        db.execute("SELECT * FROM subscription_feed WHERE id = ?", (feed_id,))
        if feed_id is not None
        else db.execute("SELECT * FROM subscription_feed ORDER BY display_order, id")
    )
    return {row["id"]: _feed(row, cipher) for row in rows}


def read_inbounds(db: sqlite3.Connection, *, inbound_id: str | None = None) -> list[InboundInfo]:
    """Return catalog labels without reading or decrypting credentials."""
    where = "" if inbound_id is None else "WHERE v.id = ?"
    rows = db.execute(
        f"""
        SELECT v.id, v.label, v.critical, v.outage, v.xui_inbound_id,
               v.node_id, n.host AS node_host, v.feed_id, f.name AS feed_name
        FROM v_inbound v
        LEFT JOIN node n ON n.id = v.node_id
        LEFT JOIN subscription_feed f ON f.id = v.feed_id
        {where}
        ORDER BY n.display_order IS NULL, n.display_order, v.display_order, v.id
        """,
        () if inbound_id is None else (inbound_id,),
    )
    return [
        InboundInfo(
            id=row["id"],
            label=row["label"],
            critical=bool(row["critical"]),
            outage=bool(row["outage"]),
            node_id=row["node_id"],
            node_host=row["node_host"],
            xui_inbound_id=row["xui_inbound_id"],
            feed_id=row["feed_id"],
            feed_name=row["feed_name"],
        )
        for row in rows
    ]


def read_client(db: sqlite3.Connection, client_id: str, cipher: Cipher) -> ClientRecord | None:
    return _read_client_matching(db, "id", client_id, cipher)


def read_client_for_telegram(db: sqlite3.Connection, telegram_id: str, cipher: Cipher) -> ClientRecord | None:
    return _read_client_matching(db, "telegram_id", telegram_id, cipher)


def _read_client_matching(
    db: sqlite3.Connection, key: Literal["id", "telegram_id"], value: str, cipher: Cipher
) -> ClientRecord | None:
    row = db.execute(f"{_CLIENT_SELECT} WHERE c.{key} = ?", (value,)).fetchone()
    if row is None:
        return None
    overrides = _read_assignments(db, client_id=row["id"]).get(row["id"], {})
    return _client(row, overrides, cipher)


def read_subscription(
    db: sqlite3.Connection, token: str, code: str, cipher: Cipher
) -> tuple[SubscriptionConfiguration, ClientRecord] | None:
    normalized = token.strip().strip("/")
    row = db.execute(
        f"""
        {_CLIENT_SELECT}
        JOIN client_subscription_key lookup ON lookup.client_id = c.id
        WHERE lookup.fingerprint = ?
        """,
        (cipher.fingerprint(normalized),),
    ).fetchone()
    return _subscription(db, row, "code", code, cipher) if row is not None else None


def read_subscription_for_client(
    db: sqlite3.Connection, client_id: str, subscription_id: str, cipher: Cipher
) -> tuple[SubscriptionConfiguration, ClientRecord] | None:
    row = db.execute(f"{_CLIENT_SELECT} WHERE c.id = ?", (client_id,)).fetchone()
    return _subscription(db, row, "id", subscription_id, cipher) if row is not None else None


def _subscription(
    db: sqlite3.Connection, row: sqlite3.Row, key: Literal["id", "code"], value: str, cipher: Cipher
) -> tuple[SubscriptionConfiguration, ClientRecord]:
    profile = db.execute(
        f"""
        SELECT s.*, l.id AS list_id, l.client_id AS list_client_id
        FROM subscription s
        JOIN inbound_list l ON l.id = {_EFFECTIVE_LIST_ID}
        WHERE s.{key} = :value
        """,
        {"value": value, "client_id": row["id"]},
    ).fetchone()
    if profile is None:
        client = _client(row, {}, cipher)
        return SubscriptionConfiguration(subscriptionTypes={}, clients=[client]), client

    list_id = profile["list_id"]
    inbounds = list(
        db.execute(
            """
        SELECT v.*
        FROM inbound_list_item i JOIN v_inbound v ON v.id = i.inbound_id
        WHERE i.list_id = ?
        ORDER BY i.position
        """,
            (list_id,),
        )
    )
    node_rows = db.execute(
        """
        SELECT n.* FROM node n
        WHERE n.id IN (
            SELECT ni.node_id FROM inbound_list_item i JOIN node_inbound ni ON ni.id = i.inbound_id
            WHERE i.list_id = ?
        )
        ORDER BY n.display_order, n.id
        """,
        (list_id,),
    )
    feed_rows = db.execute(
        """
        SELECT f.* FROM subscription_feed f
        WHERE f.id IN (
            SELECT e.feed_id FROM inbound_list_item i JOIN external_inbound e ON e.id = i.inbound_id
            WHERE i.list_id = ? AND e.feed_id IS NOT NULL
        )
        ORDER BY f.display_order, f.id
        """,
        (list_id,),
    )
    subscription_id = profile["id"]
    inbound_ids = [inbound["id"] for inbound in inbounds]
    personal = profile["list_client_id"] is not None
    client = _client(row, {subscription_id: inbound_ids} if personal else {}, cipher)
    state = SubscriptionConfiguration(
        subscriptionTypes={subscription_id: _profile(profile, [] if personal else inbound_ids, cipher)},
        nodes=_nodes(node_rows, inbounds, cipher),
        externalInbounds=_external_inbounds(inbounds, cipher),
        externalSubscriptions=[_feed(feed, cipher) for feed in feed_rows],
        clients=[client],
    )
    return state, client


def read_client_targets(
    db: sqlite3.Connection, client_id: str, cipher: Cipher
) -> tuple[ClientRecord, list[tuple[NodeRecord, list[int]]]] | None:
    row = db.execute(f"{_CLIENT_SELECT} WHERE c.id = ?", (client_id,)).fetchone()
    if row is None:
        return None
    query = f"""
        FROM subscription s
        JOIN inbound_list_item i ON i.list_id = {_EFFECTIVE_LIST_ID}
        JOIN node_inbound ni ON ni.id = i.inbound_id
    """
    values = {"client_id": row["id"]}
    inbounds = db.execute(
        f"""
        SELECT i2.*, ni.node_id, ni.xui_inbound_id, ni.xui_fallback_client_email {query}
        JOIN inbound i2 ON i2.id = ni.id
        ORDER BY s.display_order, s.id, i.position
        """,
        values,
    )
    node_rows = db.execute(
        f"SELECT n.* FROM node n WHERE n.id IN (SELECT ni.node_id {query})",
        values,
    )
    inbound_by_id = {inbound["id"]: inbound for inbound in inbounds}
    nodes = _nodes(node_rows, list(inbound_by_id.values()), cipher)
    nodes_by_id = {node.id: node for node in nodes}
    target_ids: dict[str, dict[int, None]] = {}
    for inbound in inbound_by_id.values():
        node_id = inbound["node_id"]
        target_ids.setdefault(node_id, {})[inbound["xui_inbound_id"]] = None
    overrides = _read_assignments(db, client_id=row["id"]).get(row["id"], {})
    return _client(row, overrides, cipher), [(nodes_by_id[node_id], list(ids)) for node_id, ids in target_ids.items()]


def read_admin_configuration(
    db: sqlite3.Connection,
    cipher: Cipher,
    screen: AdminScreen,
    *,
    client_id: str | None = None,
    inbound_id: str | None = None,
) -> AdminConfiguration:
    """Read the configuration fields needed to display an admin page."""
    if screen == "history":
        client = (
            None
            if client_id is None
            else db.execute(
                "SELECT id, xui_email, telegram_id, comment FROM client WHERE id = ?", (client_id,)
            ).fetchone()
        )
        nodes, externals = _catalog_labels(read_inbounds(db, inbound_id=inbound_id) if inbound_id is not None else [])
        return AdminConfiguration(
            clients=[] if client is None else [_client(client, {}, None)],
            nodes=nodes,
            externalInbounds=externals,
            subscriptionTypes={},
        )

    catalog = screen == "catalog"
    assignments = _read_assignments(db, common_only=screen not in ("clients", "catalog"))
    clients: list[ClientRecord] = []
    if screen in ("clients", "catalog"):
        clients = [
            _client(row, assignments.get(row["id"], {}), None)
            for row in db.execute("SELECT id, xui_email, telegram_id, comment FROM client ORDER BY display_order, id")
        ]
    elif screen == "client" and client_id is not None:
        client = read_client(db, client_id, cipher)
        if client is not None:
            clients = [client]

    profiles = db.execute(
        "SELECT * FROM subscription ORDER BY display_order, id"
        if screen == "subscription"
        else "SELECT id, code, label FROM subscription ORDER BY display_order, id"
    )
    common = assignments.get(None, {})
    subscription_types = {
        row["id"]: _profile(row, common[row["id"]], cipher)
        if screen == "subscription"
        else SubscriptionType(code=row["code"], label=row["label"], inboundIds=common[row["id"]])
        for row in profiles
    }

    feeds: list[ExternalSubscriptionRecord] = []
    if catalog:
        rows = list(
            db.execute(
                """
            SELECT v.id, v.label, v.critical, v.outage, v.node_id, v.xui_inbound_id,
                   v.xui_fallback_client_email, v.feed_id, v.selector_kind, v.selector
            FROM v_inbound v
            ORDER BY v.display_order, v.id
            """
            )
        )
        node_rows = db.execute(
            """
            SELECT id, host, port, base_path_ciphertext, scheme, label, xui_fallback_client_email
            FROM node ORDER BY display_order, id
            """
        )
        nodes = [
            NodeInfo.model_validate(fields) for fields in _node_fields(node_rows, rows, cipher, include_token=False)
        ]
        externals = [ExternalInboundInfo.model_validate(fields) for fields in _external_fields(rows, None)]
        feeds = list(read_feeds(db, cipher).values())
    else:
        nodes, externals = _catalog_labels(read_inbounds(db) if screen != "clients" else [])

    return AdminConfiguration(
        clients=clients,
        subscriptionTypes=subscription_types,
        nodes=nodes,
        externalInbounds=externals,
        externalSubscriptions=feeds,
    )


def _catalog_labels(inbounds: Sequence[InboundInfo]) -> tuple[list[NodeInfo], list[ExternalInboundInfo]]:
    nodes: dict[str, NodeInfo] = {}
    externals = []
    for entry in inbounds:
        fields = {"id": entry.id, "label": entry.label, "critical": entry.critical, "outage": entry.outage}
        if entry.node_id is None:
            externals.append(ExternalInboundInfo.model_validate(fields))
            continue
        if entry.node_id not in nodes:
            nodes[entry.node_id] = NodeInfo.model_validate({"id": entry.node_id, "host": entry.node_host})
        nodes[entry.node_id].inbounds.append(
            NodeInboundRecord.model_validate({**fields, "xuiInboundId": entry.xui_inbound_id})
        )
    return list(nodes.values()), externals


def _read_assignments(
    db: sqlite3.Connection, *, client_id: str | None = None, common_only: bool = False
) -> dict[str | None, dict[str, list[str]]]:
    where = ""
    values: tuple[str, ...] = ()
    if client_id is not None:
        where, values = "WHERE l.client_id = ?", (client_id,)
    elif common_only:
        where = "WHERE l.client_id IS NULL"
    rows = db.execute(
        f"""
        SELECT l.client_id, l.subscription_id, p.inbound_id FROM inbound_list l
        JOIN subscription s ON s.id = l.subscription_id
        LEFT JOIN inbound_list_item p ON p.list_id = l.id
        {where}
        ORDER BY s.display_order, s.id, p.position
        """,
        values,
    )
    assignments: dict[str | None, dict[str, list[str]]] = defaultdict(dict)
    for row in rows:
        inbound_ids = assignments[row["client_id"]].setdefault(row["subscription_id"], [])
        if row["inbound_id"] is not None:
            inbound_ids.append(row["inbound_id"])
    return assignments


def _clients(
    db: sqlite3.Connection, assignments: Mapping[str | None, dict[str, list[str]]], cipher: Cipher
) -> list[ClientRecord]:
    return [
        _client(row, assignments.get(row["id"], {}), cipher)
        for row in db.execute(f"{_CLIENT_SELECT} ORDER BY c.display_order, c.id")
    ]


def _client(row: sqlite3.Row, overrides: dict[str, list[str]], cipher: Cipher | None) -> ClientRecord:
    return ClientRecord(
        id=row["id"],
        xuiEmail=row["xui_email"],
        telegramId=row["telegram_id"],
        comment=row["comment"],
        subId=_decrypt(row["current_ciphertext"], cipher) if cipher is not None else None,
        legacySubId=_decrypt(row["legacy_ciphertext"], cipher) if cipher is not None else None,
        subscriptionInbounds=overrides,
    )


def _profile(row: sqlite3.Row, inbound_ids: list[str], cipher: Cipher) -> SubscriptionType:
    fields = {
        field: _decrypt(row[f"{field}_ciphertext"], cipher) if field in _PROTECTED_PROFILE_FIELDS else row[field]
        for field in SubscriptionMetadata.model_fields
    }
    return SubscriptionType.model_validate(
        {"code": row["code"], "label": row["label"], "inbound_ids": inbound_ids, **fields}
    )


def _nodes(rows: sqlite3.Cursor, inbounds: Sequence[sqlite3.Row], cipher: Cipher) -> list[NodeRecord]:
    return [NodeRecord.model_validate(fields) for fields in _node_fields(rows, inbounds, cipher)]


def _node_fields(
    rows: sqlite3.Cursor, inbounds: Sequence[sqlite3.Row], cipher: Cipher, *, include_token: bool = True
) -> Iterator[dict[str, Any]]:
    by_node: dict[str, list[NodeInboundRecord]] = defaultdict(list)
    for inbound in inbounds:
        if inbound["node_id"] is not None:
            by_node[inbound["node_id"]].append(
                NodeInboundRecord(
                    id=inbound["id"],
                    label=inbound["label"],
                    critical=inbound["critical"],
                    outage=inbound["outage"],
                    xuiInboundId=inbound["xui_inbound_id"],
                    xuiFallbackClientEmail=inbound["xui_fallback_client_email"],
                )
            )
    for row in rows:
        fields = {
            "id": row["id"],
            "host": row["host"],
            "port": row["port"],
            "base_path": cipher.decrypt(row["base_path_ciphertext"]),
            "scheme": row["scheme"],
            "label": row["label"],
            "xui_fallback_client_email": row["xui_fallback_client_email"],
            "inbounds": by_node[row["id"]],
        }
        if include_token:
            fields["api_token"] = cipher.decrypt(row["api_token_ciphertext"])
        yield fields


def _external_inbounds(inbounds: Sequence[sqlite3.Row], cipher: Cipher) -> list[ExternalInboundRecord]:
    return [ExternalInboundRecord.model_validate(fields) for fields in _external_fields(inbounds, cipher)]


def _external_fields(inbounds: Sequence[sqlite3.Row], cipher: Cipher | None) -> Iterator[dict[str, Any]]:
    for row in inbounds:
        if row["node_id"] is not None:
            continue
        fields = {
            "id": row["id"],
            "label": row["label"],
            "critical": bool(row["critical"]),
            "outage": bool(row["outage"]),
        }
        if row["feed_id"] is not None:
            fields.update(feed_id=row["feed_id"], selector_kind=row["selector_kind"], selector=row["selector"])
        elif cipher is not None:
            fields["uri"] = cipher.decrypt(row["static_uri_ciphertext"])
        yield fields


def _feed(row: sqlite3.Row, cipher: Cipher) -> ExternalSubscriptionRecord:
    return ExternalSubscriptionRecord(
        id=row["id"],
        name=row["name"],
        url=cipher.decrypt(row["url_ciphertext"]),
        updateInterval=row["update_interval"],
        inboundFilter=row["inbound_filter"],
    )


def _decrypt(blob: bytes | None, cipher: Cipher) -> str | None:
    return None if blob is None else cipher.decrypt(blob)
