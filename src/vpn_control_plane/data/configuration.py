from __future__ import annotations

import json
import re
from typing import Any

RawConfiguration = dict[str, Any]
ENV_TEMPLATE_RE = re.compile(r"^\$\{\{\s*env\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}$")


def same_configuration(first: RawConfiguration, second: RawConfiguration) -> bool:
    # JSON distinguishes booleans from numbers. Only subscription type keys carry display order.
    return _type_order(first) == _type_order(second) and (
        json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    )


def _type_order(raw: RawConfiguration) -> list[str]:
    types = raw.get("subscriptionTypes", raw.get("subscription_types"))
    return list(types) if isinstance(types, dict) else []
