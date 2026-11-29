import base64
import json
import sqlite3
from collections.abc import Iterator
from uuid import UUID

import pytest

from vpn_control_plane.data.models import ControlPlaneState, effective_inbound_tags
from vpn_control_plane.data.relational import (
    create_schema,
    export_rows,
    import_rows,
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

SALT = "legacy-public-salt"


@pytest.fixture
def cipher() -> Cipher:
    return Cipher(base64.urlsafe_b64encode(bytes(32)).decode("ascii"))


@pytest.fixture
def db() -> Iterator[sqlite3.Connection]:
    with sqlite3.connect(":memory:") as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        create_schema(connection)
        yield connection


@pytest.fixture
def state() -> ControlPlaneState:
    return ControlPlaneState.model_validate(
        {
            "nodes": [
                {
                    "id": 10,
                    "host": "one.example",
                    "port": 443,
                    "basePath": "protected-panel-location",
                    "apiToken": "private-node-credential",
                    "inbounds": [
                        {"tag": "one", "label": "One", "xuiInboundId": 2, "critical": True},
                        {"tag": "also-one", "label": "Alias", "xuiInboundId": 2},
                    ],
                },
                {
                    "id": 20,
                    "host": "two.example",
                    "port": 443,
                    "apiToken": "other-node-credential",
                    "inbounds": [{"tag": "two", "label": "Two", "xuiInboundId": 1, "outage": True}],
                },
            ],
            "externalInbounds": [
                {"tag": "static", "label": "Static", "uri": "vless://private-static-share@example.com"},
                {"tag": "exact", "label": "Exact", "uri": "@selected:primary"},
                {"tag": "regex", "label": "Regex", "uri": "@other:~^edge"},
            ],
            "externalSubscriptions": [
                {"name": "selected", "url": "https://one.example/private-feed-token", "updateInterval": 3},
                {"name": "other", "url": "https://two.example/other-feed-token", "updateInterval": 7},
            ],
            "clients": [
                {
                    "id": "existing-panel-email",
                    "telegramId": "1234",
                    "subId": "private-current-client-token",
                    "legacySubId": "private-legacy-client-token",
                    "subscriptionInbounds": {"empty": [], "override": ["two", "one"]},
                },
                {
                    "id": "key-from-existing-email",
                },
                {
                    "id": "email-is-not-a-subscription-key",
                    "subId": "replacement-token",
                },
            ],
            "subscriptionTypes": {
                "default": {
                    "label": "Main",
                    "profileTitle": "Main profile",
                    "profileWebPageUrl": "https://example.com/private-profile-token",
                    "supportUrl": "https://example.com/private-support-token",
                    "subscriptionUserinfo": "private-profile-userinfo",
                    "routing": "private-happ-routing",
                    "routingEnable": False,
                    "inboundTags": ["exact", "one", "static", "also-one"],
                },
                "empty": {"label": "Empty override", "inboundTags": ["regex"]},
                "override": {"label": "Personal", "inboundTags": ["regex"]},
            },
        }
    )


def test_snapshot_reconstructs_all_config_without_persisting_plaintext_credentials(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    snapshot = export_rows(db)
    serialized = json.dumps(snapshot)
    for secret in (
        "protected-panel-location",
        "private-node-credential",
        "private-static-share",
        "private-feed-token",
        "private-current-client-token",
        "private-legacy-client-token",
        "private-profile-token",
        "private-support-token",
        "private-profile-userinfo",
        "private-happ-routing",
    ):
        assert secret not in serialized
        assert secret.encode() not in db.serialize()

    with sqlite3.connect(":memory:") as restored:
        restored.row_factory = sqlite3.Row
        restored.execute("PRAGMA foreign_keys=ON")
        create_schema(restored)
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
    assert read_subscription(db, fallback.id, "default", cipher) is not None
    unknown = read_subscription(db, primary.effective_sub_id, "unknown-type", cipher)
    assert unknown is not None
    view, _ = unknown
    assert "unknown-type" not in view.subscription_types
    assert type(view).model_validate(view.model_dump(by_alias=True)) == view


def test_subscription_reads_only_selected_sources_and_keeps_explicit_empty_override(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    write_state(db, state, cipher, SALT)
    db.execute("UPDATE node SET api_token_ciphertext = X'00' WHERE public_id = 20")
    db.execute("UPDATE subscription_feed SET url_ciphertext = X'00' WHERE name = 'other'")

    match = read_subscription(db, state.clients[0].effective_sub_id, "default", cipher)

    assert match is not None
    selected, client = match
    assert effective_inbound_tags(selected, client) == ["exact", "one", "static", "also-one"]
    assert [node.id for node in selected.nodes] == [10]
    assert [feed.name for feed in selected.external_subscriptions] == ["selected"]
    assert list(selected.subscription_types) == ["default"]

    empty = read_subscription_for_client(db, client.id, "empty", cipher)
    assert empty is not None
    empty_state, empty_client = empty
    assert empty_client.subscription_inbounds == {"empty": []}
    assert effective_inbound_tags(empty_state, empty_client, "empty") == []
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
    assert [(node.id, ids) for node, ids in targets] == [(10, [2]), (20, [1])]
    assert read_client_for_telegram(db, "1234", cipher) == client
    assert read_client_for_telegram(db, "777", cipher) is None


def test_renames_keep_related_ids_and_restore_keeps_existing_snapshot(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    namespace = UUID("59045daf-8180-4653-a3b7-f0432e1f48ec")
    write_state(db, state, cipher, SALT, identity_namespace=namespace)
    previous = export_rows(db)
    renamed = read_state(db, cipher)
    renamed.external_inbounds[1].tag = "renamed"
    renamed.external_inbounds[1].uri = "@new-feed:primary"
    renamed.external_subscriptions[0].name = "new-feed"
    renamed.subscription_types["default"].inbound_tags[0] = "renamed"

    write_state(
        db,
        renamed,
        cipher,
        SALT,
        renames={
            "inbound": {"renamed": "exact"},
            "provider": {"new-feed": "selected"},
        },
    )

    current = export_rows(db)
    assert current["inbound_list"] == previous["inbound_list"]
    assert current["inbound_list_item"] == previous["inbound_list_item"]
    assert current["external_inbound"] == previous["external_inbound"]
    assert read_state(db, cipher) == renamed

    import_rows(db, previous)
    assert read_state(db, cipher) == state
    assert export_rows(db) == previous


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
    feed_id = next(iter(read_feeds(db, cipher)))
    db.execute("UPDATE client_subscription_key SET current_ciphertext = X'00' WHERE current_ciphertext IS NOT NULL")

    assert read_nodes(db, cipher) == state.nodes
    assert read_feeds(db, cipher, feed_id=feed_id) == {feed_id: state.external_subscriptions[0]}
    assert [(entry.tag, entry.node_host, entry.feed_name) for entry in read_inbounds(db)] == [
        ("one", "one.example", None),
        ("also-one", "one.example", None),
        ("two", "two.example", None),
        ("static", None, None),
        ("exact", None, "selected"),
        ("regex", None, "other"),
    ]


def test_rejects_a_subscription_key_shared_by_different_clients(
    db: sqlite3.Connection, cipher: Cipher, state: ControlPlaneState
) -> None:
    state.clients[1].legacy_sub_id = state.clients[0].sub_id

    with pytest.raises(ValueError, match="client_subscription_key"):
        write_state(db, state, cipher, SALT)
