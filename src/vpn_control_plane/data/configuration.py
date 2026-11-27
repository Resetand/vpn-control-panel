from __future__ import annotations

import json
import os
import re
from typing import Any

RawConfiguration = dict[str, Any]
ENV_TEMPLATE_RE = re.compile(r"^\$\{\{\s*env\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}$")


def resolve_env_templates(value: Any) -> Any:
    if isinstance(value, str):
        match = ENV_TEMPLATE_RE.fullmatch(value)
        if match is None:
            return value
        env_name = match.group(1)
        if env_name not in os.environ:
            raise ValueError(f"environment variable {env_name} is not set")
        return os.environ[env_name]
    if isinstance(value, list):
        return [resolve_env_templates(item) for item in value]
    if isinstance(value, dict):
        return {key: resolve_env_templates(item) for key, item in value.items()}
    return value


def same_configuration(first: RawConfiguration, second: RawConfiguration) -> bool:
    # JSON distinguishes booleans from numbers. Only subscription type keys carry display order.
    return _type_order(first) == _type_order(second) and (
        json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    )


def _type_order(raw: RawConfiguration) -> list[str]:
    types = raw.get("subscriptionTypes", raw.get("subscription_types"))
    return list(types) if isinstance(types, dict) else []
