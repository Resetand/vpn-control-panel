from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from vpn_control_plane.data.store import ControlPlaneStore, RevisionConflictError, StateValidationError


def test_two_writers_publish_one_snapshot_and_application(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    store.initialize()
    base = store.snapshot()

    def publish(label: str) -> bool:
        raw = store.read_revision(base.revision.id)
        assert raw
        next(iter(raw.raw["subscriptionTypes"].values()))["label"] = label
        try:
            store.commit(raw.raw, expected_revision=base.revision.id, actor="test", description=label, apply=True)
        except RevisionConflictError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(publish, ["First", "Second"])) == [False, True]
    latest = store.snapshot()
    assert latest.revision.id == base.revision.id + 1
    assert next(iter(latest.raw["subscriptionTypes"].values()))["label"] == latest.revision.description
    assert store.read_application(latest.revision.id) == {"status": "unverified", "results": []}
    same = store.commit(
        latest.raw, expected_revision=latest.revision.id, actor="test", description="repeat", apply=True
    )
    assert same.id == latest.revision.id
    assert store.read_application(latest.revision.id + 1) is None

    store.update_subscription("announce", "First update", actor="Telegram", description="announce")
    pending = store.snapshot().revision.id
    assert store.read_application(pending) == {"status": "unverified", "results": []}
    store.update_subscription("announce", "Second update", actor="Telegram", description="announce")
    assert store.read_application(pending) is None
    assert store.read_application(store.snapshot().revision.id) == {"status": "unverified", "results": []}


def test_backup_restores_old_access_and_separates_operational_credentials(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    store.initialize()
    first = store.snapshot()
    store.set_service_credentials(telegram_token="bot-one", backup_token="key-one")
    store.update_subscription("announce", "changed", actor="bot", description="announcement")
    store.set_service_credentials(telegram_token="bot-two", backup_token="key-two")
    head = store.snapshot()
    restored = store.commit(
        first.raw,
        expected_revision=head.revision.id,
        actor="owner",
        description="restore",
        restored_from=first.revision.id,
    )
    assert restored.id > head.revision.id
    output = tmp_path / "backup.db"
    store.online_backup(output)
    copy = ControlPlaneStore(output)
    copy.verify_backup()
    assert copy.telegram_token() == "bot-two"
    assert copy.authorize_backup("key-two")
    assert not copy.authorize_backup("key-one")
    assert copy.read_revision(head.revision.id) == head
    assert copy.snapshot().raw == first.raw
    assert b"bot-two" not in output.read_bytes()
    with pytest.raises(StateValidationError):
        ControlPlaneStore(output, key="QkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkI=").verify_backup()


def test_full_restore_recovers_historical_identity_even_if_content_matches(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "control-plane.db")
    store.initialize()
    empty = store.snapshot()
    raw = {**empty.raw, "externalInbounds": [{"id": str(uuid4()), "label": "Again", "uri": "ss://resource"}]}
    first = store.commit(raw, expected_revision=empty.revision.id, actor="test", description="add")
    removed = store.commit(empty.raw, expected_revision=first.id, actor="test", description="remove")
    replacement = {**empty.raw, "externalInbounds": [{**raw["externalInbounds"][0], "id": str(uuid4())}]}
    added = store.commit(replacement, expected_revision=removed.id, actor="test", description="recreate")

    def saved_id() -> str:
        with store.connection() as db:
            return str(db.execute("SELECT id FROM inbound WHERE label='Again'").fetchone()[0])

    new_id = saved_id()
    restored = store.commit(
        raw, expected_revision=added.id, actor="test", description="restore", restored_from=first.id
    )
    assert restored.id > added.id and saved_id() != new_id
    replay = store.commit(
        raw, expected_revision=restored.id, actor="test", description="repeat", restored_from=first.id
    )
    assert replay == restored


@pytest.mark.parametrize(
    "corrupt",
    [
        "UPDATE config_revision SET snapshot_json='{}' WHERE id=1",
        "UPDATE service_settings SET telegram_token_ciphertext=x'00'",
        "UPDATE service_settings SET public_token_salt=x'00'",
    ],
)
def test_damaged_backup_fails_before_replacement(tmp_path: Path, corrupt: str) -> None:
    import sqlite3

    from vpn_control_plane.backup.data import restore_data_backup
    from vpn_control_plane.config import Settings

    live = ControlPlaneStore(tmp_path / "live.db", token_salt="stable")
    live.initialize()
    live.set_service_credentials(telegram_token="bot-token", backup_token=None)
    live.update_subscription("announce", "latest", actor="bot", description="change")
    copy = tmp_path / "copy.db"
    live.online_backup(copy)
    with sqlite3.connect(copy) as db:
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute(corrupt)
    original = live.data_file.read_bytes()
    settings = Settings.model_validate({"VPN_DATA_FILE": live.data_file, "VPN_TELEGRAM_ADMIN_IDS": "1"})
    with copy.open("rb") as stream, pytest.raises(ValueError):
        restore_data_backup(settings, stream, offline=True)
    assert live.data_file.read_bytes() == original


def test_online_backup_omits_uncommitted_writer_changes(tmp_path: Path) -> None:
    live = ControlPlaneStore(tmp_path / "live.db")
    live.initialize()
    live.set_service_credentials(telegram_token="before", backup_token=None)
    downloaded = ControlPlaneStore(tmp_path / "copy.db")
    with live.connection(write=True) as writer:
        writer.execute("UPDATE service_settings SET telegram_token_ciphertext=?", (live.cipher.encrypt("after"),))
        live.online_backup(downloaded.data_file)
    downloaded.verify_backup()
    assert downloaded.telegram_token() == "before"
    assert live.telegram_token() == "after"
