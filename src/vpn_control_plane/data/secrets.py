from __future__ import annotations

import base64
import binascii
import hmac

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class Cipher:
    """Protect reversible secrets and derive deterministic, keyed lookup values."""

    def __init__(self, master_key: str) -> None:
        try:
            raw_key = base64.b64decode(master_key, altchars=b"-_", validate=True)
            if len(raw_key) != 32 or base64.urlsafe_b64encode(raw_key).decode("ascii") != master_key:
                raise ValueError
        except (binascii.Error, ValueError):
            raise ValueError("VPN_STORAGE_KEY must be a URL-safe base64-encoded 32-byte key") from None
        self._fernet = Fernet(base64.urlsafe_b64encode(_derive_key(raw_key, b"encryption")))
        self._fingerprint_key = _derive_key(raw_key, b"fingerprint")

    def encrypt(self, value: str) -> bytes:
        return self._fernet.encrypt(value.encode("utf-8"))

    def decrypt(self, ciphertext: bytes) -> str:
        return self._fernet.decrypt(ciphertext).decode("utf-8")

    def fingerprint(self, value: str) -> bytes:
        return hmac.digest(self._fingerprint_key, value.encode("utf-8"), "sha256")


def _derive_key(key: bytes, purpose: bytes) -> bytes:
    return HKDF(algorithm=SHA256(), length=32, salt=None, info=b"vpn-control-plane/v1/" + purpose).derive(key)
