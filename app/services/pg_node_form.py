"""The body for creating a PasarGuard node, checked before it is sent.

Shared by the web form and the bot, so both ask for what ``POST /api/node`` requires.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.numbers import normalize_number_text, parse_int

CONNECTION_TYPES = ("grpc", "rest")
# PasarGuard has no default for it; this is the value of its own form.
DEFAULT_KEEP_ALIVE_SECONDS = 60
MAX_PORT = 65535

_REQUIRED = (
    ("name", "نام"),
    ("address", "آدرس"),
    ("core_config_id", "هسته"),
    ("api_key", "API Key"),
    ("server_ca", "گواهی سرور (Server CA)"),
)


def _text(values: Mapping[str, Any], key: str) -> str:
    return str(values.get(key) or "").strip()


def missing_node_fields(values: Mapping[str, Any]) -> list[str]:
    """Persian names of the required fields that are empty."""
    return [label for key, label in _REQUIRED if not _text(values, key)]


def _bounded_int(text: str, *, low: int, high: int, message: str) -> int:
    try:
        value = parse_int(normalize_number_text(text))
    except (ValueError, OverflowError):
        raise ValueError(message) from None
    if not low <= value <= high:
        raise ValueError(message)
    return value


def node_create_payload(values: Mapping[str, Any]) -> dict[str, Any]:
    """Body for ``POST /api/node``; raises ``ValueError`` with a Persian message."""
    missing = missing_node_fields(values)
    if missing:
        raise ValueError(f"برای ساخت نود این موارد لازم است: {'، '.join(missing)}")
    connection_type = _text(values, "connection_type") or CONNECTION_TYPES[0]
    if connection_type not in CONNECTION_TYPES:
        raise ValueError("نوع اتصال نود نامعتبر است")
    payload: dict[str, Any] = {
        "name": _text(values, "name"),
        "address": _text(values, "address"),
        "connection_type": connection_type,
        "server_ca": _text(values, "server_ca"),
        "api_key": _text(values, "api_key"),
        "keep_alive": DEFAULT_KEEP_ALIVE_SECONDS,
        "core_config_id": _bounded_int(
            _text(values, "core_config_id"), low=1, high=2**31 - 1, message="شناسهٔ هسته نامعتبر است"
        ),
    }
    if _text(values, "port"):
        payload["port"] = _bounded_int(
            _text(values, "port"), low=1, high=MAX_PORT, message="پورت باید بین ۱ تا ۶۵۵۳۵ باشد"
        )
    return payload
