from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from argon2 import PasswordHasher
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from vpn_control_plane.config import Settings
from vpn_control_plane.http import admin_auth
from vpn_control_plane.http.admin_auth import AdminAuth

ORIGIN = "https://vpn.example:2096"
PASSWORD = "private owner password"
COOKIE = "__Host-vpn-admin"
CSRF = "X-CSRF-Token"
IDLE_SECONDS = 7 * 24 * 60 * 60
HARD_LIMIT_SECONDS = 14 * 24 * 60 * 60
TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
PASSWORD_HASH = TEST_HASHER.hash(PASSWORD)


def _settings(tmp_path: Path, password_hash: str | None = PASSWORD_HASH) -> Settings:
    return Settings.model_validate(
        {
            "VPN_DATA_FILE": tmp_path / "data.json",
            "VPN_ADMIN_PASSWORD_HASH": password_hash,
            "VPN_TELEGRAM_ADMIN_IDS": "1",
        }
    )


def _app(settings: Settings) -> FastAPI:
    auth = AdminAuth(settings)
    app = FastAPI()
    app.include_router(auth.router)
    protected = APIRouter(prefix="/admin/api", dependencies=[Depends(auth.require_session)])

    @protected.get("/protected")
    def read() -> dict[str, bool]:
        return {"read": True}

    @protected.post("/protected")
    def change() -> dict[str, bool]:
        return {"changed": True}

    @app.get("/public")
    def public() -> dict[str, bool]:
        return {"public": True}

    app.include_router(protected)
    return app


def _login(client: TestClient) -> dict[str, str]:
    response = client.post("/admin/api/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
    assert response.status_code == 200, response.text
    return {"Origin": ORIGIN, CSRF: response.json()["csrfToken"]}


@pytest.mark.parametrize("password_hash", [None, "", "invalid", PASSWORD_HASH[:-8] + "%bad%"])
def test_disabled_admin_does_not_block_public_routes(tmp_path: Path, password_hash: str | None) -> None:
    with TestClient(_app(_settings(tmp_path, password_hash)), base_url=ORIGIN) as client:
        assert client.get("/admin/api/session").status_code == 401
        assert client.get("/admin/api/protected").status_code == 401
        assert (
            client.post("/admin/api/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN}).status_code == 503
        )
        assert client.get("/public").status_code == 200
    assert not (tmp_path / "admin-sessions.sqlite3").exists()


def test_login_requires_https_and_writes_require_origin_and_csrf(tmp_path: Path) -> None:
    app = _app(_settings(tmp_path))
    with TestClient(app, base_url=ORIGIN.replace("https", "http")) as insecure:
        assert (
            insecure.post(
                "/admin/api/login", json={"password": PASSWORD}, headers={"Origin": str(insecure.base_url)}
            ).status_code
            == 403
        )
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.post("/admin/api/login", json={"password": PASSWORD}).status_code == 403
        login = client.post("/admin/api/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
        assert login.status_code == 200
        cookie = login.headers["set-cookie"]
        for attribute in ("HttpOnly", "Secure", "SameSite=strict", "Path=/", f"Max-Age={HARD_LIMIT_SECONDS}"):
            assert attribute in cookie
        assert "Domain=" not in cookie
        assert login.headers["cache-control"] == "no-store"
        assert set(login.json()) == {"csrfToken"}
        token = client.cookies[COOKIE]
        assert token not in login.text
        assert PASSWORD not in login.text
        session_file = tmp_path / "admin-sessions.sqlite3"
        assert session_file.stat().st_mode & 0o777 == 0o600
        assert token.encode() not in session_file.read_bytes()
        assert client.get("/admin/api/protected").status_code == 200
        assert client.post("/admin/api/protected", headers={"Origin": ORIGIN}).status_code == 403
        csrf = login.json()["csrfToken"]
        assert (
            client.post("/admin/api/protected", headers={"Origin": "https://elsewhere", CSRF: csrf}).status_code == 403
        )
        response = client.post("/admin/api/protected", headers={"Origin": ORIGIN, CSRF: csrf})
        assert response.json() == {"changed": True}
        assert response.headers["cache-control"] == "no-store"


def test_session_survives_restart_and_credential_rotation_revokes(tmp_path: Path) -> None:
    with TestClient(_app(_settings(tmp_path)), base_url=ORIGIN) as client:
        headers = _login(client)
        cookie = {COOKIE: client.cookies[COOKIE]}
    with TestClient(_app(_settings(tmp_path)), base_url=ORIGIN, cookies=cookie) as restarted:
        assert restarted.get("/admin/api/session").json() == {"csrfToken": headers[CSRF]}
        assert restarted.post("/admin/api/protected", headers=headers).status_code == 200
    with TestClient(_app(_settings(tmp_path, TEST_HASHER.hash(PASSWORD))), base_url=ORIGIN, cookies=cookie) as rotated:
        assert rotated.get("/admin/api/session").status_code == 401
    with TestClient(_app(_settings(tmp_path)), base_url=ORIGIN) as reverted:
        assert reverted.get("/admin/api/session", headers={"Cookie": f"{COOKIE}={cookie[COOKIE]}"}).status_code == 401
        _login(reverted)
        new_cookie = {COOKIE: reverted.cookies[COOKIE]}
    _app(_settings(tmp_path, None))
    with TestClient(_app(_settings(tmp_path)), base_url=ORIGIN, cookies=new_cookie) as restored:
        assert restored.get("/admin/api/session").status_code == 401


def test_polling_does_not_refresh_idle_time_and_activity_cannot_extend_hard_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_700_000_000
    monkeypatch.setattr(admin_auth, "time", lambda: now)
    with TestClient(_app(_settings(tmp_path)), base_url=ORIGIN) as client:
        _login(client)
        now += IDLE_SECONDS - 1
        assert client.get("/admin/api/session").status_code == 200
        now += 1
        assert client.get("/admin/api/session").status_code == 401

        headers = _login(client)
        for _ in range(4):
            now += 3 * 24 * 60 * 60
            assert client.post("/admin/api/session/activity", headers=headers).status_code == 204
        now += HARD_LIMIT_SECONDS - 12 * 24 * 60 * 60
        assert client.get("/admin/api/protected").status_code == 401


def test_logout_revokes_current_cookie_and_logout_all_revokes_other_devices(tmp_path: Path) -> None:
    app = _app(_settings(tmp_path))
    with TestClient(app, base_url=ORIGIN) as first, TestClient(app, base_url=ORIGIN) as second:
        first_headers = _login(first)
        second_headers = _login(second)
        first_token = first.cookies[COOKIE]
        res = first.post("/admin/api/logout", headers=first_headers)
        assert res.status_code == 204
        assert "Max-Age=0" in res.headers["set-cookie"]
        assert first.get("/admin/api/session", headers={"Cookie": f"{COOKIE}={first_token}"}).status_code == 401
        assert second.get("/admin/api/session").status_code == 200

        _login(first)
        assert (
            second.post("/admin/api/logout-all", headers={**second_headers, "Origin": "https://other"}).status_code
            == 403
        )
        assert second.post("/admin/api/logout-all", headers=second_headers).status_code == 204
        assert first.get("/admin/api/session").status_code == 401


def test_password_attempt_limit_expires_without_blocking_public_traffic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 100
    monkeypatch.setattr(admin_auth, "monotonic", lambda: now)
    with TestClient(_app(_settings(tmp_path)), base_url=ORIGIN) as client:
        for _ in range(5):
            result = client.post("/admin/api/login", json={"password": "incorrect"}, headers={"Origin": ORIGIN})
            assert result.status_code == 401
        result = client.post("/admin/api/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
        assert result.status_code == 429
        assert result.headers["Retry-After"] == "60"
        assert client.get("/public").status_code == 200
        now += 60
        _login(client)


def test_login_allows_one_expensive_verification_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(_settings(tmp_path))
    verifying = Event()
    finish = Event()
    original_verify = PasswordHasher.verify

    def slow_verify(hasher: PasswordHasher, encoded: str, password: str) -> bool:
        verifying.set()
        assert finish.wait(5)
        return original_verify(hasher, encoded, password)

    monkeypatch.setattr(PasswordHasher, "verify", slow_verify)
    with TestClient(app, base_url=ORIGIN) as client, ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(_login, client)
        try:
            assert verifying.wait(5)
            second = client.post("/admin/api/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
            assert second.status_code == 429
            assert client.get("/public").status_code == 200
        finally:
            finish.set()
        assert first.result(timeout=5)[CSRF]


def test_invalid_login_response_does_not_echo_untrusted_body(tmp_path: Path) -> None:
    private = "must not appear in response"
    with TestClient(_app(_settings(tmp_path)), base_url=ORIGIN) as client:
        response = client.post("/admin/api/login", json={"password": {"raw": private}}, headers={"Origin": ORIGIN})
        assert response.status_code == 400
        assert private not in response.text
        response = client.post(
            "/admin/api/login",
            content=b"x" * 20000,
            headers={"Origin": ORIGIN, "Content-Type": "application/json"},
        )
        assert response.status_code == 413


def test_browser_cookie_survives_adoption_of_the_pre_yoyo_database(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    settings = _settings(tmp_path)
    with TestClient(_app(settings), base_url=ORIGIN) as client:
        _login(client)
        cookie = client.cookies.get("__Host-vpn-admin")
    with closing(sqlite3.connect(settings.admin_sessions_path)) as db:
        # The predecessor stored these same session records without a migration journal.
        for table in ("_yoyo_migration", "_yoyo_log", "_yoyo_version", "yoyo_lock"):
            db.execute(f"DROP TABLE {table}")
        db.commit()
    assert cookie
    with TestClient(_app(settings), base_url=ORIGIN) as client:
        client.cookies.set("__Host-vpn-admin", cookie)
        assert client.get("/admin/api/protected").status_code == 200
