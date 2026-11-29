import pytest
from cryptography.fernet import Fernet


@pytest.fixture(autouse=True)
def storage_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VPN_STORAGE_KEY", Fernet.generate_key().decode("ascii"))
