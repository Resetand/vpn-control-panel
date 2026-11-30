from __future__ import annotations

import tarfile
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import vpn_control_plane.backup.secrets as backup_secrets
from storage import client_id, profile_id
from vpn_control_plane.backup import write_encrypted_env_backup
from vpn_control_plane.backup.data import restore_data_backup, write_data_backup
from vpn_control_plane.config import Settings
from vpn_control_plane.data import ControlPlaneStore
from vpn_control_plane.data.legacy_identity import legacy_entity_id
from vpn_control_plane.data.tokens import public_subscription_token
from vpn_control_plane.external_subscriptions.cache import ResolvedExternalInbound, ResolvedInboundsStore


@pytest.fixture
def storage_key() -> str:
    return Fernet.generate_key().decode("ascii")


def subscription_profile(announce: str) -> dict:
    return {
        "subscriptionTypes": {
            profile_id("default"): {"code": "default", "label": "Основная", "inboundIds": [], "announce": announce}
        }
    }


def test_sqlite_backup_restores_history_and_operational_credentials(tmp_path: Path, storage_key: str) -> None:
    salt = "preexisting-public-salt"
    store = ControlPlaneStore(tmp_path / "source.db", key=storage_key, token_salt=salt)
    configuration = {
        "externalSubscriptions": [
            {
                "id": legacy_entity_id("subscription_feed", "provider"),
                "name": "provider",
                "url": "https://feed.example.test/s/private",
                "updateInterval": 60,
            }
        ],
        "clients": [
            {"id": client_id("client-1"), "xuiEmail": "client-1", "subId": "active-key", "legacySubId": "old-key"}
        ],
    }
    first = store.restore({**configuration, **subscription_profile("Initial")})
    saved = store.restore({**configuration, **subscription_profile("Saved")})
    cache = ResolvedInboundsStore(store)
    source = cache.sources()[0]
    connections = [
        ResolvedExternalInbound(
            slug="node", label="Node", uri="vless://test-credential@example.test:443", updated_at="2026-11-30T00:00:00Z"
        ),
    ]
    cache.save(source, connections, refreshed_at=datetime.now(UTC))
    store.set_service_credentials(telegram_token="telegram-token", backup_token="backup-token")
    backup = write_data_backup(store, tmp_path / "backup.db")
    store.restore(subscription_profile("Later"))

    target = tmp_path / "restored.db"
    settings = Settings(_env_file=None, VPN_DATA_FILE=target, VPN_STORAGE_KEY=storage_key)
    with backup.open("rb") as stream:
        assert restore_data_backup(settings, stream, offline=True) is None

    restored = ControlPlaneStore(target, key=storage_key)
    assert restored.load_state().subscription_types[profile_id("default")].announce == "Saved"
    assert {revision.id for revision in restored.list_revisions()} == {first.id, saved.id}
    assert ResolvedInboundsStore(restored).load([source.subscription]) == {source.id: connections}
    assert restored.subscription("old-key", "default") is not None
    assert restored.subscription(public_subscription_token("active-key", salt), "default") is not None
    assert restored.telegram_token() == "telegram-token"
    assert restored.authorize_backup("backup-token")
    assert target.stat().st_mode & 0o777 == 0o600


def test_restore_requires_explicit_offline_mode_for_a_database_copy(tmp_path: Path, storage_key: str) -> None:
    source = ControlPlaneStore(tmp_path / "source.db", key=storage_key)
    source.initialize()
    backup = write_data_backup(source, tmp_path / "backup.db")
    settings = Settings(_env_file=None, VPN_DATA_FILE=tmp_path / "restored.db", VPN_STORAGE_KEY=storage_key)

    with backup.open("rb") as stream, pytest.raises(ValueError, match="stop the control plane"):
        restore_data_backup(settings, stream)

    assert not settings.data_file.exists()


def test_wrong_key_leaves_the_existing_database_in_place(tmp_path: Path, storage_key: str) -> None:
    source = ControlPlaneStore(tmp_path / "source.db", key=Fernet.generate_key().decode("ascii"))
    source.restore(subscription_profile("From backup"))
    backup = write_data_backup(source, tmp_path / "backup.db")
    settings = Settings(_env_file=None, VPN_DATA_FILE=tmp_path / "current.db", VPN_STORAGE_KEY=storage_key)
    current = ControlPlaneStore(settings.data_file, key=storage_key)
    revision = current.restore(subscription_profile("Keep"))

    with backup.open("rb") as stream, pytest.raises(ValueError, match="storage key"):
        restore_data_backup(settings, stream, offline=True)

    assert current.load_state().subscription_types[profile_id("default")].announce == "Keep"
    assert current.list_revisions() == [revision]


def test_legacy_archive_restore_creates_revision_and_preserves_credentials(tmp_path: Path, storage_key: str) -> None:
    settings = Settings(_env_file=None, VPN_DATA_FILE=tmp_path / "current.db", VPN_STORAGE_KEY=storage_key)
    store = ControlPlaneStore(settings.data_file, key=storage_key)
    initial = store.restore(subscription_profile("Current"))
    store.set_service_credentials(telegram_token="active-token", backup_token=None)
    archive_bytes = BytesIO()
    content = b'{"subscription":{"announce":"Recovered"}}'
    with tarfile.open(fileobj=archive_bytes, mode="w:gz") as archive:
        member = tarfile.TarInfo("data.json")
        member.size = len(content)
        archive.addfile(member, BytesIO(content))

    restored = restore_data_backup(settings, BytesIO(archive_bytes.getvalue()))
    duplicate = restore_data_backup(settings, BytesIO(archive_bytes.getvalue()))

    assert restored == duplicate
    assert restored is not None
    assert restored.actor == "Резервная копия"
    assert store.load_state().subscription_types[profile_id("default")].announce == "Recovered"
    assert store.telegram_token() == "active-token"
    assert store.list_revisions() == [restored, initial]


def test_restore_legacy_json_can_create_the_first_revision(
    tmp_path: Path, storage_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VPN_TELEGRAM_BOT_TOKEN", "old-bot-token")
    monkeypatch.setenv("BACKUP_HTTP_TOKEN", "old-backup-token")
    settings = Settings(_env_file=None, VPN_DATA_FILE=tmp_path / "new.db", VPN_STORAGE_KEY=storage_key)

    revision = restore_data_backup(settings, BytesIO(b'{"subscription":{"announce":"First"}}'))

    store = ControlPlaneStore.from_settings(settings)
    assert store.load_state().subscription_types[profile_id("default")].announce == "First"
    assert store.list_revisions() == [revision]
    assert store.telegram_token() == "old-bot-token"
    assert store.authorize_backup("old-backup-token")

    store.set_service_credentials(telegram_token=None, backup_token="rotated")
    restore_data_backup(settings, BytesIO(b'{"subscription":{"announce":"Second"}}'))
    assert store.telegram_token() is None
    assert store.authorize_backup("rotated")
    assert not store.authorize_backup("old-backup-token")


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
