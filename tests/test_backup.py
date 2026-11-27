from __future__ import annotations

import tarfile
from io import BytesIO
from pathlib import Path

import pytest

import vpn_control_plane.backup.secrets as backup_secrets
from vpn_control_plane.backup import write_encrypted_env_backup
from vpn_control_plane.backup.data import build_data_backup, restore_data_backup
from vpn_control_plane.data import ControlPlaneStore, StateValidationError


def test_restoring_data_archive_versions_the_raw_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "data" / "latest.json"
    monkeypatch.setenv("PROFILE_TITLE", "Resolved title")
    store = ControlPlaneStore(path)
    store.restore({"subscription": {"profileTitle": "${{ env.PROFILE_TITLE }}"}})
    initial = store.snapshot()
    original = path.read_bytes()
    assert path.is_symlink()
    backup = build_data_backup(path)
    with tarfile.open(fileobj=BytesIO(backup), mode="r:gz") as archive:
        assert archive.getnames() == ["data.json"]
        source = archive.extractfile("data.json")
        assert source is not None
        assert source.read() == original

    store.update_subscription("announce", "Changes after backup", actor="Owner", description="Announcement updated")
    restored = restore_data_backup(store, backup)
    duplicate = restore_data_backup(store, backup)

    assert restored == duplicate
    assert restored.actor == "Резервная копия"
    assert store.snapshot().raw == initial.raw
    assert len(store.list_revisions()) == 3


def test_invalid_backup_leaves_current_file_and_history_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "data" / "latest.json"
    store = ControlPlaneStore(path)
    store.restore({"subscription": {"announce": "Current"}})
    initial = store.snapshot()
    original = path.read_bytes()

    with pytest.raises(StateValidationError):
        restore_data_backup(store, b'{"defaultClientInboundTags": ["missing"]}', raw_json=True)

    assert path.read_bytes() == original
    assert store.list_revisions() == [initial.revision]


def test_restore_from_decrypted_json_creates_missing_state(tmp_path: Path) -> None:
    store = ControlPlaneStore(tmp_path / "data" / "latest.json")

    revision = restore_data_backup(store, b'{"subscription": {"announce": "Recovered"}}', raw_json=True)

    assert store.load_state().subscription_types["default"].announce == "Recovered"
    assert store.list_revisions() == [revision]


def test_secrets_backup_is_skipped_without_configured_ssh_key(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    output_path = tmp_path / "env.encrypted"
    env_file.write_text("VPN_TELEGRAM_BOT_TOKEN=secret\n", encoding="utf-8")

    result = write_encrypted_env_backup(env_file, output_path)

    assert result is None
    assert not output_path.exists()


def test_secrets_backup_encrypts_env_file_with_configured_ssh_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    output_path = tmp_path / "env.encrypted"
    env_file.write_text(
        'BACKUP_SECRETS_SSH_KEY="ssh-ed25519 AAAATEST backup"\nVPN_TELEGRAM_BOT_TOKEN=secret\n',
        encoding="utf-8",
    )
    captured: dict[str, str] = {}

    def fake_encrypt(plaintext: bytes, ssh_public_key: str) -> bytes:
        captured["ssh_public_key"] = ssh_public_key
        with tarfile.open(fileobj=BytesIO(plaintext), mode="r:gz") as archive:
            env_member = archive.extractfile(".env")
            assert env_member is not None
            captured["env"] = env_member.read().decode("utf-8")
        return b"encrypted-secrets"

    monkeypatch.setattr(backup_secrets, "encrypt_for_ssh_public_key", fake_encrypt)

    result = write_encrypted_env_backup(env_file, output_path)

    assert result == output_path
    assert output_path.read_bytes() == b"encrypted-secrets"
    assert captured == {
        "ssh_public_key": "ssh-ed25519 AAAATEST backup",
        "env": 'BACKUP_SECRETS_SSH_KEY="ssh-ed25519 AAAATEST backup"\nVPN_TELEGRAM_BOT_TOKEN=secret\n',
    }
