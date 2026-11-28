from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeVar, cast

from pydantic import BaseModel, TypeAdapter, ValidationError

from vpn_control_plane.data.configuration import RawConfiguration, resolve_env_templates, same_configuration
from vpn_control_plane.data.files import RevisionFiles, encode_json, write_atomic
from vpn_control_plane.data.models import (
    ClientRecord,
    ControlPlaneState,
    NodeRecord,
    SubscriptionMetadata,
    subscription_metadata,
)
from vpn_control_plane.data.revisions import (
    ConfigurationRevision as ConfigurationRevision,
)
from vpn_control_plane.data.revisions import (
    ConfigurationSnapshot as ConfigurationSnapshot,
)
from vpn_control_plane.data.revisions import (
    RecordKind,
    RevisionIndex,
)
from vpn_control_plane.data.subscription_types import (
    DEFAULT_SUBSCRIPTION_TYPE,
    normalize_subscription_metadata_patch,
    normalize_subscription_types,
)

T = TypeVar("T")
STATE_ADAPTER = TypeAdapter(ControlPlaneState)
CLIENTS_ADAPTER = TypeAdapter(list[ClientRecord])
logger = logging.getLogger(__name__)


class StateValidationError(ValueError):
    def __init__(self, file_path: Path, message: str) -> None:
        self.file_path = file_path
        super().__init__(f"{file_path}: {message}")


class RevisionConflictError(ValueError):
    def __init__(self, current_revision: int) -> None:
        self.current_revision = current_revision
        super().__init__(f"configuration changed to revision {current_revision}")


class ControlPlaneStore:
    def __init__(self, data_file: Path | str) -> None:
        self._data_file = Path(data_file)
        # An explicitly named configuration keeps its own namespace if several share a parent.
        directory = (
            self._data_file.parent
            if self._data_file.name == "latest.json"
            else self._data_file.with_name(f".{self._data_file.name}.versions")
        )
        self._files = RevisionFiles(directory, self._data_file)
        self._index = RevisionIndex(self._files.history / "index.sqlite3")

    @property
    def data_file(self) -> Path:
        return self._data_file

    def read_application(self, revision_id: int) -> RawConfiguration | None:
        path = self._files.history / f"apply-{revision_id}"
        try:
            report = _parse_json_object(path.read_bytes(), path)
            if report.get("status") in ("complete", "partial", "unverified") and isinstance(
                report.get("results"), list
            ):
                return report
            raise ValueError("invalid application result")
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            logger.warning("Could not read application result for revision %d", revision_id)
        return {"status": "unverified", "results": []}

    def write_application(self, revision_id: int, report: RawConfiguration) -> None:
        with self._files.locked():
            write_atomic(self._files.history / f"apply-{revision_id}", encode_json(report))

    def verify_ready(self) -> None:
        if not self._data_file.parent.exists():
            raise StateValidationError(self._data_file.parent, "data file parent directory does not exist")
        if not self._data_file.exists():
            raise StateValidationError(self._data_file, "required data file is missing")
        if not self._data_file.is_file():
            raise StateValidationError(self._data_file, "required data path is not a file")
        self.snapshot()

    def load_state(self) -> ControlPlaneState:
        revision = self._head_id()
        path = self._files.path(revision) if revision is not None else self._data_file
        return self.validate_raw(_read_json_object(path))

    def validate_raw(self, raw: RawConfiguration) -> ControlPlaneState:
        try:
            resolved = resolve_env_templates(raw)
        except ValueError as exc:
            raise StateValidationError(self._data_file, str(exc)) from exc
        return self._validate(STATE_ADAPTER, resolved)

    def load_nodes(self) -> list[NodeRecord]:
        return self.load_state().nodes

    def load_clients(self) -> list[ClientRecord]:
        return self.load_state().clients

    def snapshot(self) -> ConfigurationSnapshot:
        with self._files.locked():
            return self._current_snapshot()

    def list_revisions(
        self, *, before: int | None = None, limit: int | None = None, record: tuple[RecordKind, str] | None = None
    ) -> list[ConfigurationRevision]:
        head = self.snapshot()
        return self._index.list_revisions(head, self._read_revision, before=before, limit=limit, record=record)

    def read_revision(self, revision_id: int) -> ConfigurationSnapshot | None:
        head = self.snapshot()
        if revision_id == head.revision.id:
            return head
        if 0 < revision_id < head.revision.id and self._files.path(revision_id).is_file():
            return self._read_revision(revision_id)
        return None

    def backup_snapshot(self) -> tuple[bytes, dict[str, bytes], list[NodeRecord]]:
        head = self.snapshot()
        data = _read_file(self._files.path(head.revision.id))
        # The portable archive format predates the on-disk layout.
        history = {}
        for revision_id in range(1, head.revision.id + 1):
            raw = head.raw if revision_id == head.revision.id else _read_json_object(self._files.path(revision_id))
            metadata = _read_json_object(self._files.metadata_path(revision_id))
            history[f"{revision_id}.json"] = encode_json({**metadata, "raw": raw})
        return data, history, self.validate_raw(head.raw).nodes

    def commit(
        self, raw: RawConfiguration, *, expected_revision: int, actor: str, description: str
    ) -> ConfigurationRevision:
        with self._files.locked():
            current = self._current_snapshot()
            if current.revision.id != expected_revision:
                raise RevisionConflictError(current.revision.id)
            return self._commit(raw, current, actor=actor, description=description)

    def restore(self, raw: RawConfiguration) -> ConfigurationRevision:
        self._data_file.parent.mkdir(parents=True, exist_ok=True)
        with self._files.locked():
            self.validate_raw(raw)
            try:
                current = self._current_snapshot()
            except StateValidationError as exc:
                if exc.file_path != self._data_file or not isinstance(exc.__cause__, (FileNotFoundError, ValueError)):
                    raise
                # A restore can also replace a missing or malformed file after a disaster.
                revision_id = self._last_revision_id() + 1
            else:
                if _same_snapshot(raw, current.raw):
                    return current.revision
                revision_id = current.revision.id + 1
            revision = ConfigurationRevision(
                revision_id, datetime.now(UTC), "Резервная копия", "Конфигурация восстановлена"
            )
            self._publish(ConfigurationSnapshot(raw, revision))
            return revision

    def save_clients(self, clients: list[ClientRecord]) -> None:
        clients = self._validate(CLIENTS_ADAPTER, clients)

        def edit(raw: RawConfiguration, state: ControlPlaneState) -> None:
            if clients == state.clients:
                return
            current = {
                client.id: (item, client) for item, client in zip(raw.get("clients", []), state.clients, strict=True)
            }
            raw["clients"] = [
                _merge_model(*current[client.id], client) if client.id in current else _dump_model(client)
                for client in clients
            ]

        self._mutate(edit, actor="Система", description="Клиенты обновлены")

    def update_subscription(
        self, field: Literal["announce", "routing"], value: str | None, *, actor: str, description: str
    ) -> None:
        def edit(raw: RawConfiguration, state: ControlPlaneState) -> None:
            types = cast(dict[str, RawConfiguration], raw.get("subscriptionTypes", raw.get("subscription_types")))
            current = subscription_metadata(state, DEFAULT_SUBSCRIPTION_TYPE)
            patch = normalize_subscription_metadata_patch({field: value})
            updated = SubscriptionMetadata.model_validate({**current.model_dump(by_alias=True), **patch})
            types[DEFAULT_SUBSCRIPTION_TYPE] = _merge_model(types[DEFAULT_SUBSCRIPTION_TYPE], current, updated)

        self._mutate(edit, actor=actor, description=description)

    def upsert_client(
        self, client_id: str, update: Callable[[ClientRecord | None], ClientRecord], *, actor: str, description: str
    ) -> ClientRecord:
        def edit(raw: RawConfiguration, state: ControlPlaneState) -> ClientRecord:
            clients = cast(list[RawConfiguration], raw.get("clients", []))
            for index, client in enumerate(state.clients):
                if client.id == client_id:
                    updated = update(client)
                    clients[index] = _merge_model(clients[index], client, updated)
                    return updated
            created = update(None)
            raw["clients"] = [*clients, _dump_model(created)]
            return created

        return self._mutate(edit, actor=actor, description=description)

    def _mutate(self, edit: Callable[[RawConfiguration, ControlPlaneState], T], *, actor: str, description: str) -> T:
        with self._files.locked():
            current = self._current_snapshot()
            raw = normalize_subscription_types(current.raw)
            result = edit(raw, self.validate_raw(current.raw))
            self._commit(raw, current, actor=actor, description=description)
            return result

    def _commit(
        self, raw: RawConfiguration, current: ConfigurationSnapshot, *, actor: str, description: str
    ) -> ConfigurationRevision:
        if _same_snapshot(raw, current.raw):
            return current.revision
        self.validate_raw(raw)
        revision = ConfigurationRevision(current.revision.id + 1, datetime.now(UTC), actor, description)
        self._publish(ConfigurationSnapshot(raw, revision))
        return revision

    def _head_id(self) -> int | None:
        try:
            return self._files.current_id()
        except (OSError, ValueError) as exc:
            raise StateValidationError(self._data_file, str(exc)) from exc

    def _current_snapshot(self) -> ConfigurationSnapshot:
        head = self._head_id()
        if head is not None:
            # A crash can leave the last complete file one step ahead of the active link.
            if self._files.path(head + 1).exists():
                head = self._last_revision_id()
                result = self._read_revision(head)
                self._files.activate(head)
                return result
            return self._read_revision(head)

        # A regular file is either an installation seed or an external atomic replacement.
        # Refuse to fork an earlier journal when a caller still uses its former active path.
        legacy = self._data_file.with_name(f".{self._data_file.name}.history")
        if legacy.is_dir():
            raise StateValidationError(
                self._data_file,
                "legacy history found; migrate it with python -m vpn_control_plane.data.migrate before starting",
            )
        content = _read_file(self._data_file)
        raw = _parse_json_object(content, self._data_file)
        previous = self._last_revision_id()
        if previous:
            current = self._read_revision(previous)
            if same_configuration(current.raw, raw):
                self._files.activate(previous)
                return current
        actor, description = (
            ("Внешнее изменение", "Файл конфигурации изменён вручную")
            if previous
            else ("Система", "Исходная конфигурация")
        )
        snap = ConfigurationSnapshot(raw, ConfigurationRevision(previous + 1, datetime.now(UTC), actor, description))
        self._publish(snap, content)
        return snap

    def _publish(self, snapshot: ConfigurationSnapshot, content: bytes | None = None) -> None:
        revision = snapshot.revision
        metadata = {
            "id": revision.id,
            "created_at": revision.created_at.isoformat(),
            "actor": revision.actor,
            "description": revision.description,
        }
        # Installing the numbered file seals both its contents and its metadata.
        path = self._files.path(revision.id)
        if path.is_symlink() or path.exists():
            raise StateValidationError(path, "revision already exists")
        write_atomic(self._files.metadata_path(revision.id), encode_json(metadata))
        write_atomic(path, content if content is not None else encode_json(snapshot.raw), mode=0o400, replace=False)
        self._files.activate(revision.id)

    def _last_revision_id(self) -> int:
        # Only needed after an out-of-band replacement or restore without an active link.
        return max(
            (
                int(p.stem)
                for p in self._files.directory.glob("[0-9]*.json")
                if p.stem.isascii() and p.stem.isdecimal() and self._files.metadata_path(int(p.stem)).is_file()
            ),
            default=0,
        )

    def _read_revision(self, revision_id: int) -> ConfigurationSnapshot:
        metadata = _read_json_object(self._files.metadata_path(revision_id))
        revision = ConfigurationRevision(
            id=revision_id,
            created_at=datetime.fromisoformat(metadata["created_at"]),
            actor=metadata["actor"],
            description=metadata["description"],
        )
        return ConfigurationSnapshot(_read_json_object(self._files.path(revision_id)), revision)

    def _validate(self, adapter: TypeAdapter[T], data: Any) -> T:
        try:
            return adapter.validate_python(data)
        except ValidationError as exc:
            first_error = exc.errors(include_input=False, include_context=False)[0]
            location = ".".join(str(part) for part in first_error.get("loc", ())) or "<root>"
            message = first_error.get("msg", "validation failed")
            raise StateValidationError(self._data_file, f"{location}: {message}") from None


def _read_json_object(path: Path) -> RawConfiguration:
    return _parse_json_object(_read_file(path), path)


def _read_file(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise StateValidationError(path, str(exc)) from exc


def _parse_json_object(content: bytes, path: Path) -> RawConfiguration:
    try:
        raw = json.loads(content.decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("expected a JSON object")
        return raw
    except json.JSONDecodeError as exc:
        raise StateValidationError(path, f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
    except ValueError as exc:
        raise StateValidationError(path, str(exc)) from exc


def _dump_model(model: BaseModel) -> RawConfiguration:
    return model.model_dump(by_alias=True, mode="json", exclude_none=True)


def _same_snapshot(raw: RawConfiguration, previous: RawConfiguration) -> bool:
    return same_configuration(normalize_subscription_types(raw), normalize_subscription_types(previous))


def _merge_model(raw: RawConfiguration, current: BaseModel, updated: BaseModel) -> RawConfiguration:
    result = raw.copy()
    for name, value in current:
        new_value = getattr(updated, name)
        if new_value == value:
            continue
        alias = type(current).model_fields[name].alias or name
        key = name if name in raw else alias
        if name == "subscription_inbounds":
            new_value = _merge_overrides(raw.get(key, {}), value, new_value)
        if new_value is None:
            result.pop(key, None)
        else:
            result[key] = new_value
    return result


def _merge_overrides(
    raw: dict[str, list[str]], current: dict[str, list[str]], updated: dict[str, list[str]]
) -> dict[str, list[str]] | None:
    if not updated:
        return None
    result = {}
    for type_id, tags in updated.items():
        stored = dict(zip(current.get(type_id, []), raw.get(type_id, []), strict=True))
        result[type_id] = [stored.get(tag, tag) for tag in tags]
    return result
