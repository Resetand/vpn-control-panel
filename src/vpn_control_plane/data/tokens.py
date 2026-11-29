import hashlib
import hmac


def public_subscription_token(sub_id: str, salt: str | None) -> str:
    sub_id = sub_id.strip().strip("/")
    if not salt:
        return sub_id
    digest = hmac.new(salt.encode("utf-8"), sub_id.encode("utf-8"), hashlib.sha256).digest()
    return _base62_encode(int.from_bytes(digest, byteorder="big"))


def _base62_encode(value: int) -> str:
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    if value == 0:
        return alphabet[0]
    encoded = ""
    base = len(alphabet)
    while value:
        value, remainder = divmod(value, base)
        encoded = f"{alphabet[remainder]}{encoded}"
    return encoded
