from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from storage import seed_store
from vpn_control_plane.app import create_app
from vpn_control_plane.config import Settings
from vpn_control_plane.data.store import ControlPlaneStore
from vpn_control_plane.external_subscriptions.cache import ResolvedExternalInbound, ResolvedInboundsStore


@pytest.fixture
def admin(tmp_path: Path) -> Iterator[tuple[TestClient, ControlPlaneStore]]:
    path = tmp_path / "control-plane.db"
    store = seed_store(
        path,
        {
            "clients": [
                {"id": "one", "comment": "First client", "subId": "visible-client-key"},
                {
                    "id": "two",
                    "comment": "Second client",
                    "subId": "unrelated-client-key",
                    "subscriptionInbounds": {"default": []},
                },
            ],
            "nodes": [
                {
                    "id": 1,
                    "host": "node.example",
                    "port": 443,
                    "apiToken": "unrelated-api-token",
                    "inbounds": [{"tag": "managed", "label": "Managed node", "xuiInboundId": 1}],
                }
            ],
            "externalInbounds": [
                {"tag": "static", "label": "Static inbound", "uri": "vless://unrelated-static-token"},
                {"tag": "cached", "label": "Cached inbound", "uri": "@upstream:working"},
            ],
            "externalSubscriptions": [
                {
                    "name": "upstream",
                    "url": "https://feed.example/credential",
                    "updateInterval": 10,
                }
            ],
            "subscriptionTypes": {
                "default": {
                    "label": "Main",
                    "inboundTags": ["managed", "static", "cached"],
                    "profileTitle": "Full profile",
                },
            },
        },
    )
    cache = ResolvedInboundsStore(store)
    [source] = cache.sources()
    assert cache.save(
        source,
        [
            ResolvedExternalInbound(
                slug="working", label="Cached label", uri="vless://cache-secret", updatedAt="2026-11-30T00:00:00+00:00"
            )
        ],
        refreshed_at=datetime.now(UTC),
    )
    settings = Settings.model_validate(
        {
            "VPN_DATA_FILE": path,
            "VPN_ADMIN_PASSWORD_HASH": PasswordHasher().hash("test-password"),
            "VPN_SUBSCRIPTION_ROUTE": "/s/",
        }
    )
    client = TestClient(create_app(settings, start_telegram=False), base_url="https://testserver")
    try:
        client.headers["origin"] = "https://testserver"
        login = client.post("/admin/api/login", json={"password": "test-password"}).raise_for_status()
        client.headers["x-csrf-token"] = login.json()["csrfToken"]
        yield client, store
    finally:
        client.close()


def test_each_admin_screen_reads_its_projection_without_unrelated_credentials(
    admin: tuple[TestClient, ControlPlaneStore],
) -> None:
    client, store = admin
    full = client.get("/admin/api/state").raise_for_status().json()
    with store.connection(write=True) as db:
        db.execute("UPDATE node SET api_token_ciphertext = X'00'")
        db.execute("UPDATE external_inbound SET static_uri_ciphertext = X'00' WHERE feed_id IS NULL")
        db.execute("UPDATE subscription_feed_entry SET uri_ciphertext = X'00'")
        db.execute("""
            UPDATE client_subscription_key SET current_ciphertext = X'00'
            WHERE is_current = 1 AND client_id = (SELECT id FROM client WHERE xui_email = 'two')
        """)

    listing = client.get("/admin/api/state", params={"screen": "clients"}).raise_for_status().json()
    assert [row["id"] for row in listing["config"]["clients"]] == ["one", "two"]
    assert listing["effective"] == full["effective"]
    assert listing["config"]["nodes"] == []
    assert listing["links"] == {}
    assert "profileTitle" not in listing["config"]["subscriptionTypes"]["default"]

    detail = client.get("/admin/api/state", params={"screen": "client", "clientId": "one"}).raise_for_status().json()
    assert [row["id"] for row in detail["config"]["clients"]] == ["one"]
    assert detail["links"] == {"one": full["links"]["one"]}
    assert detail["config"]["nodes"][0]["inbounds"][0]["tag"] == "managed"
    assert detail["config"]["externalSubscriptions"] == []
    assert detail["resolved"] == {}

    catalog = client.get("/admin/api/state", params={"screen": "catalog"}).raise_for_status().json()
    assert catalog["matches"] == {"cached": {"slug": "working", "label": "Cached label"}}
    assert catalog["resolved"]["upstream"][0]["label"] == "Cached label"
    assert catalog["effective"] == full["effective"]
    assert catalog["links"] == {}

    settings = client.get("/admin/api/state", params={"screen": "subscription"}).raise_for_status().json()
    assert settings["config"]["clients"] == []
    assert settings["config"]["subscriptionTypes"] == full["config"]["subscriptionTypes"]
    assert settings["config"]["externalSubscriptions"] == []
    assert settings["links"] == {}

    history = client.get("/admin/api/state", params={"screen": "history", "clientId": "two"}).raise_for_status().json()
    assert history["revision"] == full["revision"]
    assert history["config"]["clients"] == [{"id": "two", "comment": "Second client"}]
    assert history["config"]["subscriptionTypes"] == {}
    assert history["config"]["nodes"] == []
    assert history["links"] == {}

    tag_history = (
        client.get("/admin/api/state", params={"screen": "history", "tag": "cached"}).raise_for_status().json()
    )
    assert tag_history["config"]["externalInbounds"] == [{"tag": "cached", "label": "Cached inbound"}]


def test_scoped_draft_keeps_before_labels_and_does_not_change_legacy_preview(
    admin: tuple[TestClient, ControlPlaneStore],
) -> None:
    client, store = admin
    draft = {
        "revision": store.snapshot().revision.id,
        "changes": [
            {"kind": "inbound", "key": "static", "data": {"tag": "renamed", "label": "New label"}},
            {"kind": "settings", "data": {"subscriptionTypes": {"default": {"label": "New default"}}}},
        ],
    }

    scoped = client.post("/admin/api/draft/preview?scoped=true", json=draft).raise_for_status().json()
    legacy = client.post("/admin/api/draft/preview", json=draft).raise_for_status().json()

    assert scoped["links"] == {}
    assert set(legacy["links"]) == {"one", "two"}
    assert scoped["changes"] == legacy["changes"]
    assert scoped["config"] == legacy["config"]
    assert scoped["previousNames"]["static"] == "Static inbound"
    assert scoped["previousTypeLabels"] == {"default": "Main"}


@pytest.mark.parametrize("screen", ["history", "client", "catalog"])
def test_admin_projection_is_valid_with_only_the_fields_read_for_its_screen(
    admin: tuple[TestClient, ControlPlaneStore], screen: str
) -> None:
    _, store = admin
    _, view = store.admin_configuration(screen, client_id="one", tag="cached")
    assert type(view).model_validate(view.model_dump(by_alias=True, exclude_none=True)) == view
