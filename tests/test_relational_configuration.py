import base64
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from storage import client_id, inbound_id, node_id, profile_id
from vpn_control_plane.data.legacy_identity import legacy_entity_id
from vpn_control_plane.data.models import ControlPlaneState, effective_inbound_ids
from vpn_control_plane.data.relational import (
    copy_catalog_schema,
    export_rows,
    import_rows,
    read_admin_configuration,
    read_client_for_telegram,
    read_client_targets,
    read_feeds,
    read_inbounds,
    read_nodes,
    read_state,
    read_subscription,
    read_subscription_for_client,
    write_state,
)
from vpn_control_plane.data.secrets import Cipher
from vpn_control_plane.data.tokens import public_subscription_token
from vpn_control_plane.db.migrations import create_schema

SALT = "legacy-public-salt"


def feed_id(name: str) -> str:
    return legacy_entity_id("subscription_feed", name)


@pytest.fixture
def cipher() -> Cipher:
    return Cipher(base64.urlsafe_b64encode(bytes(32)).decode("ascii"))


@pytest.fixture
def db(tmp_path: Path, cipher: Cipher) -> Iterator[sqlite3.Connection]:
    path = tmp_path / "test.db"
    create_schema(path, "control-plane", cipher)
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        yield connection


@pytest.fixture
def state() -> ControlPlaneState:
    return ControlPlaneState.model_validate(
        {
            "nodes": [
                {
                    "id": node_id(10),
                    "host": "one.example",
                    "port": 443,
                    "basePath": "protected-panel-location",
                    "apiToken": "private-node-credential",
                    "inbounds": [
                        {"id": inbound_id("one"), "label": "One", "xuiInboundId": 2, "critical": True},
                        {"id": inbound_id("also-one"), "label": "Alias", "xuiInboundId": 2},
                    ],
                },
                {
                    "id": node_id(20),
                    "host": "two.example",
                    "port": 443,
                    "apiToken": "other-node-credential",
                    "inbounds": [{"id": inbound_id("two"), "label": "Two", "xuiInboundId": 1, "outage": True}],
                },
            ],
            "externalInbounds": [
                {"id": inbound_id("static"), "label": "Static", "uri": "vless://private-static-share@example.com"},
                {
                    "id": inbound_id("exact"),
                    "label": "Exact",
                    "feedId": feed_id("selected"),
                    "selectorKind": "slug",
                    "selector": "primary",
                },
                {
                    "id": inbound_id("regex"),
                    "label": "Regex",
                    "feedId": feed_id("other"),
                    "selectorKind": "regex",
                    "selector": "^edge",
                },
            ],
            "externalSubscriptions": [
                {
                    "id": feed_id("selected"),
                    "name": "selected",
                    "url": "https://one.example/private-feed-token",
                    "updateInterval": 3,
                },
                {
                    "id": feed_id("other"),
                    "name": "other",
                    "url": "https://two.example/other-feed-token",
                    "updateInterval": 7,
                },
            ],
            "clients": [
                {
                    "id": client_id("existing-panel-email"),
                    "xuiEmail": "existing-panel-email",
                    "telegramId": "1234",
                    "subId": "private-current-client-token",
                    "legacySubId": "private-legacy-client-token",
                    "subscriptionInbounds": {
                        profile_id("empty"): [],
                        profile_id("override"): [inbound_id("two"), inbound_id("one")],
                    },
                },
                {
                    "id": client_id("key-from-existing-email"),
                    "xuiEmail": "key-from-existing-email",
                    "legacySubId": "key-from-existing-email",
                },
                {
                    "id": client_id("email-is-not-a-subscription-key"),
                    "xuiEmail": "email-is-not-a-subscription-key",
                    "subId": "replacement-token",
                },
            ],
            "subscriptionTypes": {
                profile_id("default"): {
                    "code": "default",
                    "label": "Main",
                    "profileTitle": "Main profile",
                    "profileWebPageUrl": "https://example.com/private-profile-token",
                    "supportUrl": "https://example.com/private-support-token",
                    "subscriptionUserinfo": "private-profile-userinfo",
                    "routing": "private-happ-routing",
                    "routingEnable": False,
                    "inboundIds": [inbound_id(tag) for tag in ("exact", "one", "static", "also-one")],
                },
                profile_id("empty"): {"code": "empty", "label": "Empty override", "inboundIds": [inbound_id("regex")]},
                profile_id("override"): {"code": "override", "label": "Personal", "inboundIds": [inbound_id("regex")]},
            },
        }
    )


def test_snapshot_preserves_plain_configuration_and_encrypted_panel_credentials(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    snapshot = export_rows(db)
    serialized = json.dumps(snapshot)
    node = db.execute("SELECT base_path FROM node WHERE id = ?", (node_id(10),)).fetchone()
    assert node["base_path"] == state.nodes[0].base_path
    feed = db.execute("SELECT url FROM subscription_feed WHERE id = ?", (feed_id("selected"),)).fetchone()
    assert feed["url"] == state.external_subscriptions[0].url
    external = db.execute("SELECT static_uri FROM external_inbound WHERE id = ?", (inbound_id("static"),)).fetchone()
    assert external["static_uri"] == state.external_inbounds[0].uri
    profile = state.subscription_types[profile_id("default")]
    profile_row = db.execute("""
        SELECT profile_web_page_url, support_url, routing, subscription_userinfo
        FROM subscription WHERE code = 'default'
        """).fetchone()
    assert tuple(profile_row) == (
        profile.profile_web_page_url,
        profile.support_url,
        profile.routing,
        profile.subscription_userinfo,
    )
    client = state.clients[0]
    assert (
        db.execute(
            "SELECT current_token FROM client_subscription_key WHERE client_id = ? AND is_current = 1", (client.id,)
        ).fetchone()[0]
        == client.sub_id
    )
    assert (
        db.execute(
            "SELECT legacy_token FROM client_subscription_key WHERE client_id = ? AND is_legacy = 1", (client.id,)
        ).fetchone()[0]
        == client.legacy_sub_id
    )
    for node in state.nodes:
        assert node.api_token not in serialized
        assert node.api_token.encode() not in db.serialize()

    with sqlite3.connect(":memory:") as restored:
        restored.row_factory = sqlite3.Row
        restored.execute("PRAGMA foreign_keys=ON")
        copy_catalog_schema(db, restored)
        import_rows(restored, json.loads(serialized))
        assert read_state(restored, cipher) == state
        assert export_rows(restored) == snapshot


@pytest.mark.parametrize("salt", [SALT, None])
def test_subscription_preserves_each_incoming_token_role(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState, salt: str | None
) -> None:
    write_state(db, state, cipher, salt)
    primary, fallback, replacement = state.clients
    for original in state.clients:
        public = public_subscription_token(original.effective_sub_id, salt)
        tokens = {original.effective_sub_id, public, *original.legacy_subscription_ids}
        for token in tokens:
            match = read_subscription(db, token, "default", cipher)
            assert match is not None
            _, client = match
            assert (client.id, client.sub_id, client.legacy_sub_id) == (
                original.id,
                original.sub_id,
                original.legacy_sub_id,
            )

    assert read_subscription(db, primary.id, "default", cipher) is None
    assert read_subscription(db, replacement.id, "default", cipher) is None
    assert read_subscription(db, fallback.id, "default", cipher) is None
    assert read_subscription(db, fallback.xui_email, "default", cipher) is not None
    unknown = read_subscription(db, primary.effective_sub_id, "unknown-type", cipher)
    assert unknown is not None
    view, _ = unknown
    assert not view.subscription_types
    assert type(view).model_validate(view.model_dump(by_alias=True)) == view


def test_subscription_reads_only_selected_sources_and_keeps_explicit_empty_override(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    db.execute("UPDATE node SET api_token_ciphertext = X'00' WHERE id = ?", (node_id(20),))
    db.execute("UPDATE subscription_feed SET url = '' WHERE name = 'other'")

    match = read_subscription(db, state.clients[0].effective_sub_id, "default", cipher)

    assert match is not None
    selected, client = match
    assert effective_inbound_ids(selected, client, profile_id("default")) == [
        inbound_id(tag) for tag in ("exact", "one", "static", "also-one")
    ]
    assert [node.id for node in selected.nodes] == [node_id(10)]
    assert [feed.name for feed in selected.external_subscriptions] == ["selected"]
    assert list(selected.subscription_types) == [profile_id("default")]

    empty = read_subscription_for_client(db, client.id, profile_id("empty"), cipher)
    assert empty is not None
    empty_state, empty_client = empty
    assert empty_client.subscription_inbounds == {profile_id("empty"): []}
    assert effective_inbound_ids(empty_state, empty_client, profile_id("empty")) == []
    assert not empty_state.nodes
    assert not empty_state.external_inbounds
    assert not empty_state.external_subscriptions


def test_provisioning_reads_effective_managed_targets_and_preserves_panel_identity(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)

    result = read_client_targets(db, state.clients[0].id, cipher)
    assert result is not None
    client, targets = result

    assert client == state.clients[0]
    assert [(node.id, ids) for node, ids in targets] == [(node_id(10), [2]), (node_id(20), [1])]
    assert read_client_for_telegram(db, "1234") == client
    assert read_client_for_telegram(db, "777") is None


def test_renames_keep_links_and_history_restores_the_same_entities(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    previous = export_rows(db)
    renamed = read_state(db, cipher)
    renamed.nodes[0].label = "Renamed node"
    renamed.external_inbounds[1].label = "Renamed inbound"
    renamed.external_subscriptions[0].name = "renamed-feed"
    renamed.clients[1].xui_email = "renamed-panel-email"
    renamed.subscription_types[profile_id("override")].code = "renamed-profile"

    write_state(db, renamed, cipher, SALT)

    assert read_state(db, cipher) == renamed
    selection = read_subscription(db, state.clients[1].xui_email, "renamed-profile", cipher)
    assert selection is not None
    assert selection[1].xui_email == "renamed-panel-email"
    assert selection[0].external_subscriptions == [renamed.external_subscriptions[1]]
    default_view = read_subscription(db, state.clients[1].xui_email, "default", cipher)
    assert default_view is not None
    assert default_view[0].external_subscriptions == [renamed.external_subscriptions[0]]
    current = export_rows(db)
    assert current["inbound_list"] == previous["inbound_list"]
    assert current["inbound_list_item"] == previous["inbound_list_item"]
    assert current["external_inbound"] == previous["external_inbound"]
    assert [node["api_token_ciphertext"] for node in current["node"]] == [
        node["api_token_ciphertext"] for node in previous["node"]
    ]

    import_rows(db, previous)
    assert read_state(db, cipher) == state
    assert export_rows(db) == previous


def test_recreated_client_receives_a_new_identity(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    removed = state.clients.pop(0)
    write_state(db, state, cipher, SALT)
    replacement = removed.model_copy(
        update={"id": str(uuid4()), "sub_id": "a-new-subscription-token", "legacy_sub_id": None}
    )
    state.clients.insert(0, replacement)

    write_state(db, state, cipher, SALT)

    assert read_client_targets(db, removed.id, cipher) is None
    assert read_subscription(db, removed.effective_sub_id, "default", cipher) is None
    matches = read_subscription(db, replacement.effective_sub_id, "default", cipher)
    assert matches is not None
    assert matches[1].id == replacement.id


def test_rewriting_same_configuration_keeps_ciphertext(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    previous = export_rows(db)

    write_state(db, read_state(db, cipher), cipher, SALT)

    assert export_rows(db) == previous


def test_catalog_and_feed_readers_return_independent_projections(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    selected_feed_id = feed_id("selected")

    assert read_nodes(db, cipher) == state.nodes
    assert read_feeds(db, feed_id=selected_feed_id) == {selected_feed_id: state.external_subscriptions[0]}
    assert [(entry.id, entry.node_host, entry.feed_id) for entry in read_inbounds(db)] == [
        (inbound_id("one"), "one.example", None),
        (inbound_id("also-one"), "one.example", None),
        (inbound_id("two"), "two.example", None),
        (inbound_id("static"), None, None),
        (inbound_id("exact"), None, feed_id("selected")),
        (inbound_id("regex"), None, feed_id("other")),
    ]


def test_admin_catalog_returns_editable_sources_without_reading_panel_credentials(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    db.execute("UPDATE node SET api_token_ciphertext = X'00'")

    catalog = read_admin_configuration(db, "catalog")

    assert catalog.nodes[0].base_path == state.nodes[0].base_path
    assert "apiToken" not in catalog.nodes[0].model_dump(by_alias=True)
    assert catalog.external_inbounds[0].uri == state.external_inbounds[0].uri
    assert catalog.external_subscriptions == state.external_subscriptions
    assert all(client.sub_id is None and client.legacy_sub_id is None for client in catalog.clients)

    client_view = read_admin_configuration(db, "client", client_id=state.clients[0].id)
    assert client_view.clients == state.clients[:1]
    assert all(inbound.uri is None for inbound in client_view.external_inbounds)
    assert not client_view.external_subscriptions


def test_rejects_a_subscription_key_shared_by_different_clients(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    state.clients[1].legacy_sub_id = state.clients[0].sub_id

    with pytest.raises(ValueError, match="client_subscription_key"):
        write_state(db, state, cipher, SALT)
