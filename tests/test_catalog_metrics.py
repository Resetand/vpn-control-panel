from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from storage import inbound_id, seed_store
from vpn_control_plane.catalog_metrics import render_inbound_info
from vpn_control_plane.config import Settings
from vpn_control_plane.data import ControlPlaneStore
from vpn_control_plane.http.routes import create_router

STATE = {
    "nodes": [
        {
            "id": 1,
            "host": "eu.example.test",
            "port": 2053,
            "apiToken": "token",
            "inbounds": [{"tag": "eu", "label": '🇳🇱 "Quoted"', "xuiInboundId": 1, "critical": True}],
        }
    ],
    "externalSubscriptions": [{"name": "blanc", "url": "https://provider.example.test/sub", "updateInterval": 60}],
    "externalInbounds": [
        {"tag": "blanc-de", "label": "🇩🇪 Германия", "uri": "@blanc:germany", "outage": True},
        {"tag": "raw", "label": "Raw", "uri": "vless://raw#Raw"},
    ],
    "clients": [],
}


def test_renders_one_info_series_per_inbound_with_its_declared_facts(tmp_path: Path) -> None:
    text = render_inbound_info(seed_store(tmp_path / "control-plane.db", STATE).load_inbounds())

    assert text.splitlines()[2:] == [
        f'vpn_inbound_info{{inbound_id="{inbound_id("eu")}",name="🇳🇱 \\"Quoted\\"",node="eu.example.test",provider="",'
        'critical="true",outage="false"} 1',
        f'vpn_inbound_info{{inbound_id="{inbound_id("blanc-de")}",name="🇩🇪 Германия",node="",provider="blanc",'
        'critical="false",outage="true"} 1',
        f'vpn_inbound_info{{inbound_id="{inbound_id("raw")}",name="Raw",node="",provider="",'
        'critical="false",outage="false"} 1',
    ]
    assert "# TYPE vpn_inbound_info gauge" in text


def test_catalog_route_serves_metrics_without_secrets(tmp_path: Path) -> None:
    seed_store(tmp_path / "control-plane.db", STATE)
    settings = Settings.model_validate(
        {
            "VPN_DATA_FILE": str(tmp_path / "control-plane.db"),
            "VPN_SUBSCRIPTION_DOMAIN": "example.test",
            "VPN_TELEGRAM_ADMIN_IDS": "1",
        }
    )
    app = FastAPI()
    app.include_router(create_router(settings, ControlPlaneStore(tmp_path / "control-plane.db")))

    response = TestClient(app).get("/catalog/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert f'inbound_id="{inbound_id("blanc-de")}"' in response.text
    assert "token" not in response.text
    assert "provider.example.test" not in response.text
