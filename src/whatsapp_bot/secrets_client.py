from __future__ import annotations

import json
from typing import Any


class SecretsClient:
    def __init__(self, client: Any):
        self._client = client
        self._cache: dict[str, str] = {}

    def get_secret(self, name: str, use_cache: bool = True) -> str:
        if use_cache and name in self._cache:
            return self._cache[name]

        response = self._client.get_secret_value(SecretId=name)
        value = response.get("SecretString", "")
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict) and "value" in parsed:
                value = str(parsed["value"])
        except json.JSONDecodeError:
            pass

        self._cache[name] = value
        return value


_singleton: SecretsClient | None = None


def default_secrets_client() -> SecretsClient:
    global _singleton
    if _singleton is None:
        import boto3

        _singleton = SecretsClient(boto3.client("secretsmanager"))
    return _singleton

