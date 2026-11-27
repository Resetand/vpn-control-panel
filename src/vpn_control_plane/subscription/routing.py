import base64
import binascii
import json

ROUTING_PREFIXES = ("happ://routing/onadd/", "happ://routing/add/")


def is_valid_happ_routing(value: str) -> bool:
    payload = ""
    for prefix in ROUTING_PREFIXES:
        if value.startswith(prefix):
            payload = value.removeprefix(prefix)
            break
    if not payload:
        return False

    padding = "=" * (-len(payload) % 4)
    try:
        decoded = base64.b64decode(payload + padding, validate=True).decode("utf-8")
        json.loads(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return True
