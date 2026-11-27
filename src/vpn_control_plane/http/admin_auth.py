from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
from collections import deque
from collections.abc import Iterator
from contextlib import closing, contextmanager
from getpass import GetPassWarning, getpass
from pathlib import Path
from threading import Lock
from time import monotonic, time
from typing import Annotated
from warnings import catch_warnings, simplefilter

from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from vpn_control_plane.config import Settings

logger = logging.getLogger(__name__)
COOKIE_NAME = "__Host-vpn-admin"
CSRF_HEADER = "X-CSRF-Token"
IDLE_SECONDS = 7 * 24 * 60 * 60
MAX_AGE_SECONDS = 14 * 24 * 60 * 60
LOGIN_WINDOW_SECONDS = 60
LOGIN_ATTEMPTS_PER_PEER = 5
LOGIN_ATTEMPTS_TOTAL = 30
PASSWORD_MAX_LENGTH = 1024
LOGIN_BODY_MAX_BYTES = 16 * 1024
NO_STORE = {"Cache-Control": "no-store"}
PASSWORD_HASHER = PasswordHasher()


class _LoginBody(BaseModel):
    password: Annotated[str, Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)]


class _SessionInfo(BaseModel):
    csrfToken: str


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _csrf_token(token: str) -> str:
    return hmac.digest(token.encode("ascii"), b"vpn-admin-csrf", "sha256").hex()


def _configured_password_hash(settings: Settings) -> str:
    encoded = settings.admin_password_hash.get_secret_value() if settings.admin_password_hash else ""
    if not encoded:
        return ""
    try:
        params = extract_parameters(encoded)
        # These bounds keep a misconfigured hash from exhausting the service during verification.
        if (
            params.type is Type.ID
            and params.version == 19
            and 8 <= params.memory_cost <= 128 * 1024
            and 1 <= params.time_cost <= 6
            and 1 <= params.parallelism <= 8
        ):
            # The verifier also validates the salt and tag encoding. A random probe is never logged.
            PASSWORD_HASHER.verify(encoded, secrets.token_bytes(32))
    except VerifyMismatchError:
        return encoded
    except (InvalidHashError, VerificationError, ValueError):
        pass
    logger.warning("Admin access is disabled because the password hash is invalid")
    return ""


class _SessionStore:
    def __init__(self, path: Path, password_hash: str) -> None:
        self._path = path
        self._credential = _digest(password_hash)
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS admin_credential (id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS admin_session (
                       token_digest TEXT PRIMARY KEY, created_at INTEGER NOT NULL, last_activity_at INTEGER NOT NULL
                   )"""
            )
            if not self._credential_matches(db):
                db.execute("DELETE FROM admin_session")
                db.execute("INSERT OR REPLACE INTO admin_credential VALUES (1, ?)", (self._credential,))

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path)) as db, db:
            yield db

    def _credential_matches(self, db: sqlite3.Connection) -> bool:
        row = db.execute(
            "SELECT 1 FROM admin_credential WHERE id = 1 AND fingerprint = ?", (self._credential,)
        ).fetchone()
        return row is not None

    def create(self, previous_token: str) -> str | None:
        token = secrets.token_urlsafe(32)
        now = int(time())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self._credential_matches(db):
                return None
            db.execute(
                "DELETE FROM admin_session WHERE created_at <= ? OR last_activity_at <= ? OR token_digest = ?",
                (now - MAX_AGE_SECONDS, now - IDLE_SECONDS, _digest(previous_token)),
            )
            db.execute("INSERT INTO admin_session VALUES (?, ?, ?)", (_digest(token), now, now))
        return token

    def authorize(self, token: str, *, active: bool) -> bool:
        now = int(time())
        conditions = """token_digest = ? AND created_at > ? AND last_activity_at > ?
                        AND EXISTS (SELECT 1 FROM admin_credential WHERE id = 1 AND fingerprint = ?)"""
        args = (_digest(token), now - MAX_AGE_SECONDS, now - IDLE_SECONDS, self._credential)
        with self._connect() as db:
            if active:
                touched = db.execute(
                    f"UPDATE admin_session SET last_activity_at = MAX(last_activity_at, ?) WHERE {conditions}",
                    (now, *args),
                ).rowcount
                return touched == 1
            return db.execute(f"SELECT 1 FROM admin_session WHERE {conditions}", args).fetchone() is not None

    def revoke(self, token: str, *, all_sessions: bool) -> None:
        digest = _digest(token)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self._credential_matches(db):
                return
            removed = db.execute("DELETE FROM admin_session WHERE token_digest = ?", (digest,)).rowcount
            if all_sessions and removed:
                db.execute("DELETE FROM admin_session")


class AdminAuth:
    def __init__(self, settings: Settings) -> None:
        self._password_hash = _configured_password_hash(settings)
        self._sessions = None
        self._attempts: deque[tuple[float, str]] = deque()
        self._attempts_lock = Lock()
        self._verification_slot = Lock()
        path = settings.admin_sessions_path
        if self._password_hash or path.exists():
            try:
                self._sessions = _SessionStore(path, self._password_hash)
            except (OSError, sqlite3.Error):
                logger.error("Admin access is disabled because the session store is unavailable")
                self._password_hash = ""

        self.router = APIRouter(prefix=f"{settings.admin_prefix}/api")
        self.router.add_api_route("/login", self._login, methods=["POST"])
        self.router.add_api_route("/session", self._session, methods=["GET"])
        self.router.add_api_route(
            "/session/activity",
            self._activity,
            methods=["POST"],
            status_code=204,
            response_class=Response,
        )
        self.router.add_api_route("/logout", self._logout, methods=["POST"], status_code=204, response_class=Response)
        self.router.add_api_route(
            "/logout-all",
            self._logout_all,
            methods=["POST"],
            status_code=204,
            response_class=Response,
        )

    @staticmethod
    def _require_same_origin(request: Request) -> None:
        origin = f"{request.url.scheme}://{request.url.netloc}"
        if request.url.scheme != "https" or request.headers.getlist("origin") != [origin]:
            raise HTTPException(403, "Admin requests must use the panel origin", headers=NO_STORE)

    def require_session(self, request: Request, response: Response) -> str:
        response.headers.update(NO_STORE)
        token = request.cookies.get(COOKIE_NAME, "")
        if request.url.scheme != "https" or not self._password_hash or self._sessions is None or not token:
            raise HTTPException(401, "Admin login required", headers=NO_STORE)
        if len(token) != 43 or not token.isascii():
            raise HTTPException(401, "Admin login required", headers=NO_STORE)
        active = request.method not in {"GET", "HEAD", "OPTIONS"}
        if active:
            self._require_same_origin(request)
            supplied_csrf = request.headers.get(CSRF_HEADER, "")
            if not hmac.compare_digest(supplied_csrf.encode(), _csrf_token(token).encode()):
                raise HTTPException(403, "Invalid CSRF token", headers=NO_STORE)
        if not self._sessions.authorize(token, active=active):
            raise HTTPException(401, "Admin login required", headers=NO_STORE)
        return token

    def _record_login_attempt(self, peer: str) -> None:
        rate_headers = {**NO_STORE, "Retry-After": str(LOGIN_WINDOW_SECONDS)}
        with self._attempts_lock:
            now = monotonic()
            while self._attempts and self._attempts[0][0] <= now - LOGIN_WINDOW_SECONDS:
                self._attempts.popleft()
            if (
                len(self._attempts) >= LOGIN_ATTEMPTS_TOTAL
                or sum(attempt_peer == peer for _, attempt_peer in self._attempts) >= LOGIN_ATTEMPTS_PER_PEER
            ):
                raise HTTPException(429, "Too many login attempts", headers=rate_headers)
            self._attempts.append((now, peer))

    def _verify_password(self, password: str) -> None:
        if not self._verification_slot.acquire(blocking=False):
            raise HTTPException(429, "Try again shortly", headers={**NO_STORE, "Retry-After": "1"})
        try:
            PASSWORD_HASHER.verify(self._password_hash, password)
        except VerifyMismatchError:
            raise HTTPException(401, "Incorrect password", headers=NO_STORE) from None
        except (InvalidHashError, VerificationError):
            raise HTTPException(503, "Admin login is unavailable", headers=NO_STORE) from None
        finally:
            self._verification_slot.release()

    async def _login(self, request: Request, response: Response) -> _SessionInfo:
        self._require_same_origin(request)
        if not self._password_hash or self._sessions is None:
            raise HTTPException(503, "Admin login is unavailable", headers=NO_STORE)
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Expected a JSON login request", headers=NO_STORE)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > LOGIN_BODY_MAX_BYTES:
                raise HTTPException(413, "Login request is too large", headers=NO_STORE)
            body.extend(chunk)
        try:
            password = _LoginBody.model_validate_json(body).password
        except ValidationError:
            raise HTTPException(400, "Invalid login request", headers=NO_STORE) from None

        peer = request.client.host if request.client else ""
        self._record_login_attempt(peer)
        await run_in_threadpool(self._verify_password, password)
        token = await run_in_threadpool(self._sessions.create, request.cookies.get(COOKIE_NAME, ""))
        if token is None:
            raise HTTPException(503, "Admin login is unavailable", headers=NO_STORE)
        response.headers.update(NO_STORE)
        response.set_cookie(COOKIE_NAME, token, max_age=MAX_AGE_SECONDS, secure=True, httponly=True, samesite="strict")
        return _SessionInfo(csrfToken=_csrf_token(token))

    def _session(self, request: Request, response: Response) -> _SessionInfo:
        return _SessionInfo(csrfToken=_csrf_token(self.require_session(request, response)))

    def _activity(self, request: Request, response: Response) -> None:
        self.require_session(request, response)

    def _logout(self, request: Request, response: Response) -> None:
        self._end_session(request, response, all_sessions=False)

    def _logout_all(self, request: Request, response: Response) -> None:
        self._end_session(request, response, all_sessions=True)

    def _end_session(self, request: Request, response: Response, *, all_sessions: bool) -> None:
        token = self.require_session(request, response)
        assert self._sessions is not None
        self._sessions.revoke(token, all_sessions=all_sessions)
        response.delete_cookie(COOKIE_NAME, secure=True, httponly=True, samesite="strict")


def print_password_hash() -> None:
    with catch_warnings():
        simplefilter("error", GetPassWarning)
        try:
            password = getpass("Admin password: ")
            confirmation = getpass("Repeat admin password: ")
        except (GetPassWarning, EOFError):
            raise SystemExit("A terminal with hidden input is required") from None
    if not 1 <= len(password) <= PASSWORD_MAX_LENGTH:
        raise SystemExit(f"Use a password with 1 to {PASSWORD_MAX_LENGTH} characters")
    if password != confirmation:
        raise SystemExit("Passwords do not match")
    print(PASSWORD_HASHER.hash(password))
