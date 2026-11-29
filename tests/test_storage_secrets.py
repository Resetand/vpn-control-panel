import pytest
from cryptography.fernet import Fernet, InvalidToken

from vpn_control_plane.data.secrets import Cipher


def test_cipher_recovers_encrypted_values_and_rejects_a_different_storage_key() -> None:
    key = Fernet.generate_key().decode("ascii")
    cipher = Cipher(key)
    ciphertext = cipher.encrypt("vpn://секрет")

    assert Cipher(key).decrypt(ciphertext) == "vpn://секрет"
    assert cipher.encrypt("vpn://секрет") != ciphertext
    with pytest.raises(InvalidToken):
        Cipher(Fernet.generate_key().decode("ascii")).decrypt(ciphertext)


def test_fingerprint_matches_across_restarts_and_depends_on_the_storage_key() -> None:
    key = Fernet.generate_key().decode("ascii")
    fingerprint = Cipher(key).fingerprint("access-token")

    assert Cipher(key).fingerprint("access-token") == fingerprint
    assert Cipher(key).fingerprint("another-token") != fingerprint
    assert Cipher(Fernet.generate_key().decode("ascii")).fingerprint("access-token") != fingerprint


def test_invalid_key_error_does_not_expose_the_input() -> None:
    with pytest.raises(ValueError, match="VPN_STORAGE_KEY must be a URL-safe base64-encoded 32-byte key"):
        Cipher("incorrect-format")
