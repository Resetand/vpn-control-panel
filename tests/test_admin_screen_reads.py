from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from storage import client_id, inbound_id, profile_id, seed_store
from vpn_control_plane.app import create_app
from vpn_control_plane.config import Settings
from vpn_control_plane.data.legacy_identity import legacy_entity_id
from vpn_control_plane.data.store import ControlPlaneStore
from vpn_control_plane.external_subscriptions.cache import ResolvedExternalInbound, ResolvedInboundsStore
from vpn_control_plane.external_subscriptions.service import ExternalSubscriptionService

ONE_ID = client_id("one")
TWO_ID = client_id("two")
DEFAULT_ID = profile_id("default")
CACHED_ID = inbound_id("cached")
STATIC_ID = inbound_id("static")
MANAGED_ID = inbound_id("managed")
FEED_ID = legacy_entity_id("subscription_feed", "upstream")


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

    listing = client.get("/admin/api/state", params={"screen": "clients"}).raise_for_status().json()
    assert [row["id"] for row in listing["config"]["clients"]] == [ONE_ID, TWO_ID]
    assert listing["effective"] == full["effective"]
    assert listing["config"]["nodes"] == []
    assert listing["config"]["externalInbounds"] == []
    assert listing["config"]["externalSubscriptions"] == []
    assert listing["links"] == {}
    assert "profileTitle" not in listing["config"]["subscriptionTypes"][DEFAULT_ID]

    detail = client.get("/admin/api/state", params={"screen": "client", "clientId": ONE_ID}).raise_for_status().json()
    assert [row["id"] for row in detail["config"]["clients"]] == [ONE_ID]
    assert detail["links"] == {ONE_ID: full["links"][ONE_ID]}
    assert detail["config"]["nodes"][0]["inbounds"][0]["id"] == MANAGED_ID
    assert detail["config"]["externalSubscriptions"] == []
    assert all("uri" not in row for row in detail["config"]["externalInbounds"])
    assert detail["resolved"] == {}

    response = client.get("/admin/api/state", params={"screen": "catalog"}).raise_for_status()
    assert response.headers["Cache-Control"] == "no-store"
    catalog = response.json()
    assert catalog["matches"] == {CACHED_ID: {"slug": "working", "label": "Cached label"}}
    assert catalog["resolved"][FEED_ID][0]["label"] == "Cached label"
    assert catalog["effective"] == full["effective"]
    assert catalog["links"] == {}
    assert catalog["config"]["externalSubscriptions"][0]["url"] == "https://feed.example/credential"
    statics = {row["id"]: row["uri"] for row in catalog["config"]["externalInbounds"] if "uri" in row}
    assert statics == {STATIC_ID: "vless://unrelated-static-token"}
    assert "apiToken" not in catalog["config"]["nodes"][0]
    assert "uri" not in catalog["resolved"][FEED_ID][0]
    assert full["config"]["externalInbounds"] == catalog["config"]["externalInbounds"]
    assert full["config"]["externalSubscriptions"] == catalog["config"]["externalSubscriptions"]

    settings = client.get("/admin/api/state", params={"screen": "subscription"}).raise_for_status().json()
    assert settings["config"]["clients"] == []
    assert settings["config"]["subscriptionTypes"] == full["config"]["subscriptionTypes"]
    assert settings["config"]["externalSubscriptions"] == []
    assert settings["links"] == {}

    history = client.get("/admin/api/state", params={"screen": "history", "clientId": TWO_ID}).raise_for_status().json()
    assert history["revision"] == full["revision"]
    assert history["config"]["clients"] == [{"id": TWO_ID, "xuiEmail": "two", "comment": "Second client"}]
    assert history["config"]["subscriptionTypes"] == {}
    assert history["config"]["nodes"] == []
    assert history["config"]["externalSubscriptions"] == []
    assert history["links"] == {}

    for identity, label in ((CACHED_ID, "Cached inbound"), (STATIC_ID, "Static inbound")):
        inbound_history = (
            client.get("/admin/api/state", params={"screen": "history", "inboundId": identity})
            .raise_for_status()
            .json()
        )
        assert inbound_history["config"]["externalInbounds"] == [{"id": identity, "label": label}]

    client.cookies.clear()
    assert client.get("/admin/api/state", params={"screen": "catalog"}).status_code == 401


def test_scoped_draft_keeps_before_labels_and_omits_capability_links(
    admin: tuple[TestClient, ControlPlaneStore],
) -> None:
    client, store = admin
    draft = {
        "revision": store.snapshot().revision.id,
        "changes": [
            {"kind": "inbound", "id": STATIC_ID, "data": {"label": "New label"}},
            {"kind": "provider", "id": FEED_ID, "data": {"updateInterval": 20}},
            {"kind": "settings", "data": {"subscriptionTypes": {DEFAULT_ID: {"label": "New default"}}}},
        ],
    }

    scoped = client.post("/admin/api/draft/preview?scoped=true", json=draft).raise_for_status().json()
    full = client.post("/admin/api/draft/preview", json=draft).raise_for_status().json()

    assert scoped["links"] == {}
    assert set(full["links"]) == {ONE_ID, TWO_ID}
    assert scoped["changes"] == full["changes"]
    assert scoped["config"] == full["config"]
    assert scoped["previousNames"][STATIC_ID] == "Static inbound"
    assert scoped["previousTypeLabels"] == {DEFAULT_ID: "Main"}
    assert next(row for row in scoped["config"]["externalInbounds"] if row["id"] == STATIC_ID)["uri"] == (
        "vless://unrelated-static-token"
    )
    assert scoped["config"]["externalSubscriptions"][0]["url"] == "https://feed.example/credential"


def test_draft_exposes_current_form_values_with_masked_diff(
    admin: tuple[TestClient, ControlPlaneStore],
) -> None:
    client, store = admin
    uri = "ss://updated-static-value"
    url = "https://feed.example/updated-url"
    draft = {
        "revision": store.snapshot().revision.id,
        "changes": [
            {"kind": "inbound", "id": STATIC_ID, "data": {"uri": uri}},
            {"kind": "provider", "id": FEED_ID, "data": {"url": url}},
        ],
    }
    result = client.post("/admin/api/draft/preview", json=draft).raise_for_status().json()

    assert result["config"]["externalSubscriptions"][0]["url"] == url
    assert next(row for row in result["config"]["externalInbounds"] if row["id"] == STATIC_ID)["uri"] == uri
    assert "apiToken" not in result["config"]["nodes"][0]
    assert len(result["changes"]) == 2
    for change in result["changes"]:
        assert change["before"] == change["after"] == "••••"


@pytest.mark.parametrize("screen", ["history", "client", "catalog"])
def test_admin_projection_is_valid_with_only_the_fields_read_for_its_screen(
    admin: tuple[TestClient, ControlPlaneStore], screen: str
) -> None:
    _, store = admin
    _, view = store.admin_configuration(screen, client_id=ONE_ID, inbound_id=CACHED_ID)
    assert type(view).model_validate(view.model_dump(by_alias=True, exclude_none=True)) == view


def test_missing_client_card_returns_404_but_creation_view_is_available(
    admin: tuple[TestClient, ControlPlaneStore],
) -> None:
    client, _ = admin
    assert client.get("/admin/api/state", params={"screen": "client", "clientId": str(uuid4())}).status_code == 404
    assert (
        client.get("/admin/api/state", params={"screen": "client"}).raise_for_status().json()["config"]["clients"] == []
    )


def test_refresh_updates_only_requested_feed_without_starting_apply(
    admin: tuple[TestClient, ControlPlaneStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store = admin
    fetched: list[str] = []

    async def fetch_bodies(_service: ExternalSubscriptionService, urls: set[str]) -> dict[str, str | None]:
        fetched.extend(urls)
        return {url: "vless://synthetic@upstream.example:443#Refreshed" for url in urls}

    monkeypatch.setattr(ExternalSubscriptionService, "_fetch_bodies", fetch_bodies)
    revision = store.snapshot().revision.id
    assert client.post("/admin/api/apply", json={"provider": FEED_ID}).status_code == 422
    assert client.post(f"/admin/api/feeds/{uuid4()}/refresh").status_code == 404
    assert fetched == []

    result = client.post(f"/admin/api/feeds/{FEED_ID}/refresh").raise_for_status().json()

    assert result == {
        "revision": revision,
        "applicationStatus": "complete",
        "application": [{"name": "upstream", "ok": True, "detail": "Источник обновлён"}],
    }
    assert fetched == ["https://feed.example/credential"]
    catalog = client.get("/admin/api/state", params={"screen": "catalog"}).raise_for_status().json()
    assert catalog["resolved"][FEED_ID][0]["label"] == "Refreshed"
    assert catalog["application"]["status"] == "not_requested"
