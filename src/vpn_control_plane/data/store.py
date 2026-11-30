from __future__ import annotations

import asyncio
import fcntl
import hmac
import json
import os
import secrets
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from pydantic import ValidationError

from vpn_control_plane.data import relational
from vpn_control_plane.data.configuration import RawConfiguration, same_configuration
from vpn_control_plane.data.models import (
    AdminConfiguration,
    ClientRecord,
    ControlPlaneState,
    ExternalSubscriptionRecord,
    NodeRecord,
    SubscriptionConfiguration,
)
from vpn_control_plane.data.revisions import (
    ConfigurationRevision,
    ConfigurationSnapshot,
    RecordKind,
    revision_records,
)
from vpn_control_plane.data.secrets import Cipher
from vpn_control_plane.data.subscription_types import DEFAULT_SUBSCRIPTION_TYPE
from vpn_control_plane.db import migrations
from vpn_control_plane.db.locking import directory_lock

SNAPSHOT_FORMAT = 3

if TYPE_CHECKING:
    from vpn_control_plane.config import Settings

PANEL_LOCK_TIMEOUT = 30.0


type RecordOrigins = dict[tuple[RecordKind, str], int]
type RestoreConfiguration = Callable[[ControlPlaneState | None, str | None, RecordOrigins, int], RawConfiguration]


class StateValidationError(ValueError):
    def __init__(self, file_path: Path, message: str) -> None:
        self.file_path = file_path
        super().__init__(f"{file_path}: {message}")


class PanelWriteTimeout(TimeoutError):
    pass


class RevisionConflictError(ValueError):
    def __init__(self, current_revision: int) -> None:
        self.current_revision = current_revision
        super().__init__(f"configuration changed to revision {current_revision}")


def _available_xui_email(clients: list[ClientRecord], *, preferred: str | None = None) -> str:
    assigned_ids = {client.xui_email for client in clients}
    candidate = preferred or secrets.token_hex(4)
    while candidate in assigned_ids:
        candidate = secrets.token_hex(4)
    return candidate


def _raw(state: ControlPlaneState) -> RawConfiguration:
    return state.model_dump(mode="json", by_alias=True, exclude_none=True)


def _revision(row: sqlite3.Row) -> ConfigurationRevision:
    return ConfigurationRevision(
        row["id"], datetime.fromisoformat(row["created_at"]), row["actor"], row["description"], row["restored_from"]
    )


def _head(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT COALESCE(MAX(id), 0) FROM config_revision").fetchone()[0])


class ControlPlaneStore:
    def __init__(self, data_file: Path | str, *, key: str | None = None, token_salt: str | None = None) -> None:
        self.data_file = Path(data_file)
        key = key or os.environ.get("VPN_STORAGE_KEY")
        if not key:
            raise StateValidationError(self.data_file, "VPN_STORAGE_KEY is required")
        self.cipher = Cipher(key)
        self._initial_salt = token_salt if token_salt is not None else os.environ.get("VPN_SUBSCRIPTION_TOKEN_SALT")

    @classmethod
    def from_settings(cls, settings: Settings, *, path: Path | None = None) -> ControlPlaneStore:
        key = settings.storage_key.get_secret_value() if settings.storage_key else None
        salt = settings.subscription_token_salt.get_secret_value() if settings.subscription_token_salt else None
        return cls(path or settings.data_file, key=key, token_salt=salt)

    @contextmanager
    def _transaction(self, *, write: bool, initialize: bool = False) -> Iterator[sqlite3.Connection]:
        path = self.data_file
        try:
            if initialize:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with directory_lock(path.parent, exclusive=initialize):
                if initialize and not path.exists() and not path.is_symlink():
                    with migrations.candidate_file(path) as candidate:
                        migrations.create_schema(candidate, "control-plane", self.cipher)
                        with self._open(candidate, write=True, fresh=True) as db:
                            yield db
                else:
                    with self._open(path, write=write) as db:
                        yield db
        except sqlite3.IntegrityError as exc:
            raise StateValidationError(path, f"configuration constraint failed: {exc}") from None
        except (OSError, sqlite3.DatabaseError) as exc:
            raise StateValidationError(path, str(exc)) from None

    @contextmanager
    def _open(self, path: Path, *, write: bool = False, fresh: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(migrations.connect(path, write=write)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if fresh:
                db.execute(
                    "INSERT INTO service_settings(id,key_fingerprint,public_token_salt) VALUES(1,?,?)",
                    (self.cipher.fingerprint("storage-key-check/v1"), self._initial_salt or None),
                )
            if not migrations.inspect_database(db, "control-plane").current:
                raise StateValidationError(self.data_file, "database requires migration: run make db-migrate")
            try:
                migrations.check_key(db, self.cipher)
            except ValueError as exc:
                raise StateValidationError(self.data_file, str(exc)) from None
            yield db
            db.commit()

    def migrate_schema(self, *, private_copy: bool = False) -> None:
        try:
            migrations.migrate(
                self.data_file,
                "control-plane",
                cipher=self.cipher,
                verify=self._verify_candidate,
                private_copy=private_copy,
            )
        except (OSError, sqlite3.DatabaseError) as exc:
            raise StateValidationError(self.data_file, str(exc)) from None

    def _verify_candidate(self, path: Path) -> None:
        with self._open(path) as db:
            self._verify_backup(db)

    @contextmanager
    def connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self._transaction(write=write) as db:
            yield db

    def initialize(self) -> None:
        with self._transaction(write=True, initialize=True) as db:
            if not _head(db):
                self._publish(
                    db,
                    self.validate_raw(
                        {
                            "subscriptionTypes": {
                                str(uuid4()): {"code": DEFAULT_SUBSCRIPTION_TYPE, "label": "Основная", "inboundIds": []}
                            }
                        }
                    ),
                    ConfigurationRevision(1, datetime.now(UTC), "Система", "Исходная конфигурация"),
                )

    def verify_ready(self) -> None:
        # SQLite may need to roll back an interrupted writer before the first read.
        with self.connection(write=True) as db:
            if not _head(db):
                raise StateValidationError(self.data_file, "configuration is missing")

    def verify_backup(self) -> None:
        with self.connection() as db:
            self._verify_backup(db)

    def _verify_backup(self, db: sqlite3.Connection) -> None:
        if (
            db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise StateValidationError(self.data_file, "database integrity check failed")
        head = _head(db)
        if not head:
            raise StateValidationError(self.data_file, "empty configuration history")
        relational.read_state(db, self.cipher)
        self._token_salt(db)
        if db.execute("SELECT 1 FROM subscription_feed_entry WHERE typeof(uri) <> 'text' LIMIT 1").fetchone():
            raise StateValidationError(self.data_file, "invalid cached subscription feed URI")
        telegram_token = db.execute("SELECT telegram_token_ciphertext FROM service_settings").fetchone()[0]
        if telegram_token is not None:
            self.cipher.decrypt(telegram_token)
        for (revision,) in db.execute("SELECT id FROM config_revision"):
            saved_rows = self._snapshot_rows(db, revision)
            if revision == head:
                if saved_rows != relational.export_rows(db):
                    raise StateValidationError(self.data_file, "configuration differs from the published revision")
            else:
                self._snapshot_state(db, saved_rows)

    def online_backup(self, output: Path) -> None:
        if output.resolve() == self.data_file.resolve():
            raise ValueError("backup destination must differ from the active database")
        fd, name = tempfile.mkstemp(dir=output.parent, prefix=".backup-")
        os.close(fd)
        try:
            with (
                directory_lock(self.data_file.parent, exclusive=False),
                closing(migrations.connect(self.data_file)) as db,
            ):
                db.execute("BEGIN")
                migrations.inspect_database(db, "control-plane")
                migrations.check_key(db, self.cipher)
                with closing(sqlite3.connect(name)) as destination:
                    db.backup(destination)
            os.replace(name, output)
        finally:
            Path(name).unlink(missing_ok=True)

    def _token_salt(self, db: sqlite3.Connection) -> str | None:
        salt = db.execute("SELECT public_token_salt FROM service_settings").fetchone()[0]
        if salt is None or isinstance(salt, str):
            return salt
        raise StateValidationError(self.data_file, "invalid public subscription token salt")

    @property
    def token_salt(self) -> str | None:
        with self.connection() as db:
            return self._token_salt(db)

    def set_service_credentials(self, *, telegram_token: str | None, backup_token: str | None) -> None:
        with self.connection(write=True) as db:
            self._set_service_credentials(db, telegram_token=telegram_token, backup_token=backup_token)

    def _set_service_credentials(
        self, db: sqlite3.Connection, *, telegram_token: str | None, backup_token: str | None
    ) -> None:
        db.execute(
            "UPDATE service_settings SET telegram_token_ciphertext=?, backup_token_fingerprint=?",
            (
                self.cipher.encrypt(telegram_token) if telegram_token else None,
                self.cipher.fingerprint("backup-token/" + backup_token) if backup_token else None,
            ),
        )

    def telegram_token(self) -> str | None:
        with self.connection() as db:
            encrypted = db.execute("SELECT telegram_token_ciphertext FROM service_settings").fetchone()[0]
            return self.cipher.decrypt(encrypted) if encrypted else None

    def backup_enabled(self) -> bool:
        with self.connection() as db:
            return bool(db.execute("SELECT backup_token_fingerprint IS NOT NULL FROM service_settings").fetchone()[0])

    def authorize_backup(self, token: str) -> bool:
        with self.connection() as db:
            expected = db.execute("SELECT backup_token_fingerprint FROM service_settings").fetchone()[0]
            return expected is not None and hmac.compare_digest(
                expected, self.cipher.fingerprint("backup-token/" + token)
            )

    def validate_raw(self, raw: RawConfiguration) -> ControlPlaneState:
        try:
            return ControlPlaneState.model_validate(raw)
        except ValidationError as exc:
            problem = exc.errors(include_input=False, include_context=False)[0]
            where = ".".join(str(part) for part in problem["loc"]) or "configuration"
            raise StateValidationError(self.data_file, f"{where}: {problem['msg']}") from None

    def load_state(self) -> ControlPlaneState:
        with self.connection() as db:
            return relational.read_state(db, self.cipher)

    def load_nodes(self) -> list[NodeRecord]:
        with self.connection() as db:
            return relational.read_nodes(db, self.cipher)

    def load_feeds(self) -> list[ExternalSubscriptionRecord]:
        with self.connection() as db:
            return list(relational.read_feeds(db).values())

    def load_inbounds(self) -> list[relational.InboundInfo]:
        with self.connection() as db:
            return relational.read_inbounds(db)

    def subscription(self, token: str, code: str) -> tuple[SubscriptionConfiguration, ClientRecord] | None:
        with self.connection() as db:
            return relational.read_subscription(db, token, code, self.cipher)

    def client_subscription(
        self, client_id: str, profile_id: str
    ) -> tuple[SubscriptionConfiguration, ClientRecord] | None:
        with self.connection() as db:
            return relational.read_subscription_for_client(db, client_id, profile_id, self.cipher)

    def has_subscription_type(self, code: str) -> bool:
        with self.connection() as db:
            return db.execute("SELECT 1 FROM subscription WHERE code=?", (code,)).fetchone() is not None

    def client_targets(self, client_id: str) -> tuple[ClientRecord, list[tuple[NodeRecord, list[int]]]] | None:
        with self.connection() as db:
            return relational.read_client_targets(db, client_id, self.cipher)

    def admin_configuration(
        self, screen: relational.AdminScreen, *, client_id: str | None = None, inbound_id: str | None = None
    ) -> tuple[ConfigurationRevision, AdminConfiguration]:
        with self.connection() as db:
            row = db.execute(
                "SELECT id, created_at, actor, description, restored_from FROM config_revision ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                raise StateValidationError(self.data_file, "configuration is missing")
            state = relational.read_admin_configuration(db, screen, client_id=client_id, inbound_id=inbound_id)
            return _revision(row), state

    def snapshot(self) -> ConfigurationSnapshot:
        with self.connection() as db:
            row = db.execute(
                "SELECT id,created_at,actor,description,restored_from FROM config_revision ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                raise StateValidationError(self.data_file, "configuration is missing")
            return ConfigurationSnapshot(_raw(relational.read_state(db, self.cipher)), _revision(row))

    def _snapshot_rows(self, db: sqlite3.Connection, revision_id: int) -> relational.SnapshotRows:
        row = db.execute(
            "SELECT snapshot_format,snapshot_json FROM config_revision WHERE id=?", (revision_id,)
        ).fetchone()
        if row is None or row[0] != SNAPSHOT_FORMAT:
            raise StateValidationError(self.data_file, f"unknown revision or snapshot format: {revision_id}")
        rows: relational.SnapshotRows = json.loads(row[1])
        return rows

    def read_revision(self, revision_id: int) -> ConfigurationSnapshot | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT id,created_at,actor,description,restored_from FROM config_revision WHERE id=?", (revision_id,)
            ).fetchone()
            if row is None:
                return None
            rows = self._snapshot_rows(db, revision_id)
            return ConfigurationSnapshot(_raw(self._snapshot_state(db, rows)), _revision(row))

    def _snapshot_state(self, db: sqlite3.Connection, rows: relational.SnapshotRows) -> ControlPlaneState:
        with closing(sqlite3.connect(":memory:")) as history:
            history.row_factory = sqlite3.Row
            history.execute("PRAGMA foreign_keys=ON")
            relational.copy_catalog_schema(db, history)
            relational.import_rows(history, rows)
            return relational.read_state(history, self.cipher)

    def list_revisions(
        self, *, before: int | None = None, limit: int | None = None, record: tuple[RecordKind, str] | None = None
    ) -> list[ConfigurationRevision]:
        sql = "SELECT id, created_at, actor, description, restored_from FROM config_revision WHERE id < ?"
        args: list[object] = [before if before is not None else 2**63 - 1]
        if record is not None:
            sql += " AND id IN (SELECT revision_id FROM config_revision_change WHERE kind=? AND identity=?)"
            args.extend((record[0], self.cipher.fingerprint(record[1].strip())))
        with self.connection() as db:
            return [
                _revision(row)
                for row in db.execute(sql + " ORDER BY id DESC LIMIT ?", [*args, limit if limit is not None else -1])
            ]

    def _publish(
        self,
        db: sqlite3.Connection,
        state: ControlPlaneState,
        revision: ConfigurationRevision,
        *,
        previous: ControlPlaneState | None = None,
        restored_from: int | None = None,
        apply: bool = False,
    ) -> None:
        if restored_from is not None:
            relational.import_rows(db, self._snapshot_rows(db, restored_from))
        relational.write_state(
            db,
            state,
            self.cipher,
            self._token_salt(db),
        )
        rows = relational.export_rows(db)
        snapshot = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        db.execute(
            "INSERT INTO config_revision(id,created_at,actor,description,snapshot_format,snapshot_json,restored_from) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                revision.id,
                revision.created_at.isoformat(),
                revision.actor,
                revision.description,
                SNAPSHOT_FORMAT,
                snapshot,
                restored_from,
            ),
        )
        old = revision_records(previous) if previous else {}
        new = revision_records(state)
        db.executemany(
            "INSERT INTO config_revision_change VALUES(?,?,?)",
            (
                (kind, self.cipher.fingerprint(identity), revision.id)
                for kind, identity in old.keys() | new.keys()
                if old.get((kind, identity)) != new.get((kind, identity))
            ),
        )
        if apply:
            self._begin_attempt(db, revision.id)

    def import_revision(
        self,
        raw: RawConfiguration,
        revision: ConfigurationRevision,
        application: RawConfiguration | None = None,
    ) -> None:
        state = self.validate_raw(raw)
        with self._transaction(write=True, initialize=True) as db:
            head = _head(db)
            if revision.id != head + 1:
                raise StateValidationError(self.data_file, "imported revisions must be contiguous")
            self._publish(
                db,
                state,
                revision,
                previous=relational.read_state(db, self.cipher) if head else None,
            )
            if application is not None:
                self._finish_attempt(db, self._begin_attempt(db, revision.id), application)

    def _commit(
        self,
        db: sqlite3.Connection,
        state: ControlPlaneState,
        *,
        actor: str,
        description: str,
        restored_from: int | None = None,
        apply: bool = False,
    ) -> ConfigurationRevision:
        head = _head(db)
        current = relational.read_state(db, self.cipher)
        if same_configuration(_raw(current), _raw(state)):
            return _revision(
                db.execute(
                    "SELECT id,created_at,actor,description,restored_from FROM config_revision WHERE id=?", (head,)
                ).fetchone()
            )
        result = ConfigurationRevision(head + 1, datetime.now(UTC), actor, description, restored_from)
        self._publish(db, state, result, previous=current, restored_from=restored_from, apply=apply)
        return result

    def commit(
        self,
        raw: RawConfiguration,
        *,
        expected_revision: int,
        actor: str,
        description: str,
        apply: bool = False,
        restored_from: int | None = None,
    ) -> ConfigurationRevision:
        state = self.validate_raw(raw)
        with self.connection(write=True) as db:
            head = _head(db)
            if head != expected_revision:
                raise RevisionConflictError(head)
            return self._commit(
                db,
                state,
                actor=actor,
                description=description,
                apply=apply,
                restored_from=restored_from,
            )

    def restore(
        self,
        raw: RawConfiguration | None = None,
        *,
        prepare: RestoreConfiguration | None = None,
        telegram_token: str | None = None,
        backup_token: str | None = None,
    ) -> ConfigurationRevision:
        """Publish a restored configuration, optionally preparing it against the live revision."""
        if (raw is None) == (prepare is None):
            raise ValueError("provide a configuration or a restore preparation function")
        state = self.validate_raw(raw) if raw is not None else None
        with self._transaction(write=True, initialize=True) as db:
            head = _head(db)
            if prepare is not None:
                current = relational.read_state(db, self.cipher) if head else None
                origins = self._record_origins(db, current) if current is not None else {}
                state = self.validate_raw(prepare(current, self._token_salt(db), origins, head + 1))
            assert state is not None
            if not head:
                first = ConfigurationRevision(1, datetime.now(UTC), "Резервная копия", "Конфигурация восстановлена")
                self._publish(db, state, first)
                self._set_service_credentials(db, telegram_token=telegram_token, backup_token=backup_token)
                return first
            return self._commit(db, state, actor="Резервная копия", description="Конфигурация восстановлена")

    def _record_origins(self, db: sqlite3.Connection, state: ControlPlaneState) -> RecordOrigins:
        return {
            (kind, identity): origin
            for kind, identity in revision_records(state)
            if (
                origin := db.execute(
                    "SELECT min(revision_id) FROM config_revision_change WHERE kind = ? AND identity = ?",
                    (kind, self.cipher.fingerprint(identity)),
                ).fetchone()[0]
            )
            is not None
        }

    def update_subscription(
        self, field: Literal["announce", "routing"], value: str | None, *, actor: str, description: str
    ) -> None:
        with self.connection(write=True) as db:
            state = relational.read_state(db, self.cipher)
            profile = next(p for p in state.subscription_types.values() if p.code == DEFAULT_SUBSCRIPTION_TYPE)
            setattr(profile, field, value or None)
            if field == "routing" and not value:
                profile.routing_enable = None
            self._commit(db, state, actor=actor, description=description)

    def reserve_client(
        self, *, comment: str, telegram_id: str | None, generate_token: Callable[[], str]
    ) -> ClientRecord:
        """Reserve the panel identity and public key before contacting any node."""
        with self.connection(write=True) as db:
            existing = relational.read_client_for_telegram(db, telegram_id) if telegram_id else None
            if existing and existing.sub_id:
                return existing
            state = relational.read_state(db, self.cipher)
            if existing:
                record = existing.model_copy(
                    update={"sub_id": generate_token(), "legacy_sub_id": existing.effective_sub_id}
                )
                state.clients = [record if c.id == record.id else c for c in state.clients]
            else:
                record = ClientRecord(
                    id=str(uuid4()),
                    xuiEmail=_available_xui_email(state.clients, preferred=telegram_id),
                    comment=comment,
                    telegramId=telegram_id,
                    subId=generate_token(),
                )
                state.clients.append(record)
            self._commit(db, state, actor="Telegram", description="Клиент зарегистрирован")
            return record

    @staticmethod
    def _begin_attempt(db: sqlite3.Connection, revision_id: int) -> int:
        row = db.execute(
            "INSERT INTO config_apply_attempt(revision_id,started_at,status) VALUES(?,?, 'unverified') RETURNING id",
            (revision_id, datetime.now(UTC).isoformat()),
        ).fetchone()
        return int(row[0])

    def begin_application(self, revision_id: int) -> int:
        with self.connection(write=True) as db:
            return self._begin_attempt(db, revision_id)

    @staticmethod
    def _finish_attempt(db: sqlite3.Connection, attempt: int, report: RawConfiguration) -> None:
        db.execute("UPDATE config_apply_attempt SET status=? WHERE id=?", (report["status"], attempt))
        db.executemany(
            "INSERT INTO config_apply_result VALUES(?,?,?)",
            ((attempt, index, json.dumps(row, ensure_ascii=False)) for index, row in enumerate(report["results"])),
        )

    def finish_application(self, attempt: int, report: RawConfiguration) -> None:
        with self.connection(write=True) as db:
            self._finish_attempt(db, attempt, report)

    def publication_attempt(self, revision_id: int) -> int:
        with self.connection() as db:
            row = db.execute("SELECT min(id) FROM config_apply_attempt WHERE revision_id=?", (revision_id,)).fetchone()
            return int(row[0])

    def read_application(self, revision_id: int) -> RawConfiguration | None:
        with self.connection() as db:
            row = db.execute(
                """
                SELECT id,status,revision_id FROM config_apply_attempt
                WHERE revision_id = :revision
                   OR (revision_id < :revision AND :revision = (SELECT MAX(id) FROM config_revision))
                ORDER BY revision_id DESC, id DESC LIMIT 1
                """,
                {"revision": revision_id},
            ).fetchone()
            # Only the active revision inherits a pending retry. History keeps its own receipts.
            if row is None or (row[2] != revision_id and row[1] == "complete"):
                return None
            results = db.execute(
                "SELECT result_json FROM config_apply_result WHERE attempt_id=? ORDER BY position", (row[0],)
            )
            return {"status": row[1], "results": [json.loads(item[0]) for item in results]}

    @asynccontextmanager
    async def panel_writes(self) -> AsyncIterator[None]:
        # Bulk apply owns the panel state across its list-and-reconcile pass.
        async with self._panel_lock("apply"):
            yield

    @asynccontextmanager
    async def client_panel_writes(self, email: str) -> AsyncIterator[None]:
        lock = self.cipher.fingerprint(f"panel-client/v1/{email.casefold()}").hex()
        async with self._panel_lock("apply", shared=True), self._panel_lock(f"client-{lock}"):
            yield

    @asynccontextmanager
    async def node_panel_writes(self, endpoint: str) -> AsyncIterator[None]:
        # Client mutations rewrite inbound settings and shared client records.
        lock = self.cipher.fingerprint(f"panel-node/v1/{endpoint}").hex()
        async with self._panel_lock(f"node-{lock}"):
            yield

    @asynccontextmanager
    async def _panel_lock(self, name: str, *, shared: bool = False) -> AsyncIterator[None]:
        database = self.data_file.resolve()
        lock = database.with_name(f"{database.name}.{name}.lock")
        fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        operation = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        try:
            try:
                async with asyncio.timeout(PANEL_LOCK_TIMEOUT):
                    while True:
                        try:
                            fcntl.flock(fd, operation | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            await asyncio.sleep(0.05)
            except TimeoutError as exc:
                raise PanelWriteTimeout("timed out waiting for panel writes") from exc
            yield
        finally:
            os.close(fd)
