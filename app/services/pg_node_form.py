"""The bodies for creating and editing a PasarGuard node, checked before they are sent.

Creating is shared by the web form and the bot, so both ask for what ``POST /api/node`` requires.
Editing sends only what changed: PasarGuard restarts a node whose core or keep-alive is written.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from app.services.numbers import parse_float
from app.services.pg_form_numbers import (
    BYTES_PER_GB,
    MAX_PORT,
    NO_RESET,
    PORT_MSG,
    bounded_int,
    form_text,
    gigabytes_to_bytes,
    number_text,
    reset_strategy,
)

CONNECTION_TYPES = ("grpc", "rest")
# PasarGuard has no default for it; this is the value of its own form.
DEFAULT_KEEP_ALIVE_SECONDS = 60
MAX_KEEP_ALIVE_SECONDS = 86400
MAX_COEFFICIENT = 1000

CORE_MSG = "شناسهٔ هسته نامعتبر است"
CONNECTION_MSG = "نوع اتصال نود نامعتبر است"
KEEP_ALIVE_MSG = "زمان زنده نگه‌داشتن باید بین ۰ تا ۸۶۴۰۰ ثانیه باشد"
COEFFICIENT_MSG = "ضریب مصرف باید بین ۰ تا ۱۰۰۰ باشد"
DATA_LIMIT_MSG = "سقف مصرف نامعتبر است"
FINGERPRINT_MSG = "اثر انگشت گواهی باید ۶۴ رقم هگز (SHA-256) باشد"
FINGERPRINT_VERSION_MSG = "اثر انگشت گواهی فقط در پاسارگارد ۶ یا تازه‌تر کار می‌کند و پنل شما چنین نسخه‌ای نشان نداد؛ نود ساخته نشد"

# From this major version PasarGuard trusts a node by PEM, by fingerprint, or by the system's own authorities.
OPTIONAL_CERTIFICATE_MAJOR = 6
CERTIFICATE = "server_ca"
FINGERPRINT = "certificate_sha256"
_FINGERPRINT = re.compile(r"[0-9a-fA-F]{64}|[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){31}")

_REQUIRED = (
    ("name", "نام"),
    ("address", "آدرس"),
    ("core_config_id", "هسته"),
    ("api_key", "API Key"),
    (CERTIFICATE, "گواهی سرور (Server CA)"),
)


def missing_node_fields(values: Mapping[str, Any], *, certificate_optional: bool = False) -> list[str]:
    """Persian names of the required fields that are empty."""
    return [
        label for key, label in _REQUIRED
        if not form_text(values, key) and not (certificate_optional and key == CERTIFICATE)
    ]


def _connection_type(text: str) -> str:
    if text not in CONNECTION_TYPES:
        raise ValueError(CONNECTION_MSG)
    return text


def _coefficient(text: str) -> float:
    try:
        value = parse_float(text)
    except ValueError:
        raise ValueError(COEFFICIENT_MSG) from None
    if not 0 <= value <= MAX_COEFFICIENT:  # also refuses NaN
        raise ValueError(COEFFICIENT_MSG)
    return value


def _limit_bytes(text: str) -> int:
    return gigabytes_to_bytes(text, message=DATA_LIMIT_MSG)


def _port(text: str) -> int:
    return bounded_int(text, low=1, high=MAX_PORT, message=PORT_MSG)


def _core_id(text: str) -> int:
    return bounded_int(text, low=1, high=2**31 - 1, message=CORE_MSG)


def _keep_alive(text: str) -> int:
    return bounded_int(text, low=0, high=MAX_KEEP_ALIVE_SECONDS, message=KEEP_ALIVE_MSG)


def _fingerprint(text: str) -> str:
    if not _FINGERPRINT.fullmatch(text):
        raise ValueError(FINGERPRINT_MSG)
    return text.replace(":", "").lower()


# Form field -> (PasarGuard field, reader). An empty field is never sent.
_FIELDS: dict[str, tuple[str, Callable[[str], Any]]] = {
    "name": ("name", str),
    "address": ("address", str),
    "port": ("port", _port),
    "api_port": ("api_port", _port),
    "connection_type": ("connection_type", _connection_type),
    "core_config_id": ("core_config_id", _core_id),
    "keep_alive": ("keep_alive", _keep_alive),
    "usage_coefficient": ("usage_coefficient", _coefficient),
    "data_limit_gb": ("data_limit", _limit_bytes),
    "data_limit_reset_strategy": ("data_limit_reset_strategy", reset_strategy),
    "api_key": ("api_key", str),
    CERTIFICATE: (CERTIFICATE, str),
    FINGERPRINT: (FINGERPRINT, _fingerprint),
}
# Never shown back: the page only offers to replace them.
SECRET_FIELDS = ("api_key", CERTIFICATE)


def node_form_values(node: Mapping[str, Any]) -> dict[str, str]:
    """What the edit form shows for ``node``; the key and the certificate are left out."""
    values = {
        name: str(node.get(field) if node.get(field) is not None else "")
        for name, (field, _read) in _FIELDS.items()
        if name not in SECRET_FIELDS
    }
    if FINGERPRINT not in node:
        del values[FINGERPRINT]
    coefficient = node.get("usage_coefficient")
    values["usage_coefficient"] = f"{float(1 if coefficient is None else coefficient):g}"
    values["data_limit_gb"] = number_text(int(node.get("data_limit") or 0) / BYTES_PER_GB)
    values["data_limit_reset_strategy"] = values["data_limit_reset_strategy"] or NO_RESET
    return values


def new_node_values(*, certificate_optional: bool = False) -> dict[str, str]:
    """What the create form starts with; the fingerprint is part of it only where the panel reads one."""
    blank = {FINGERPRINT: None} if certificate_optional else {}
    return {**node_form_values(blank), "connection_type": CONNECTION_TYPES[0], "port": "62050", "api_port": "62051",
            "keep_alive": str(DEFAULT_KEEP_ALIVE_SECONDS)}


def node_create_payload(values: Mapping[str, Any], *, certificate_optional: bool = False) -> dict[str, Any]:
    """Body for ``POST /api/node``; raises ``ValueError`` with a Persian message."""
    missing = missing_node_fields(values, certificate_optional=certificate_optional)
    if missing:
        raise ValueError(f"برای ساخت نود این موارد لازم است: {'، '.join(missing)}")
    filled = {name: form_text(values, name) for name in _FIELDS if form_text(values, name)}
    if FINGERPRINT in filled and not certificate_optional:
        # An older panel ignores it without a word, and the operator would believe it is checked.
        raise ValueError(FINGERPRINT_VERSION_MSG)
    filled.setdefault("connection_type", CONNECTION_TYPES[0])
    filled.setdefault("keep_alive", str(DEFAULT_KEEP_ALIVE_SECONDS))
    return {_FIELDS[name][0]: _FIELDS[name][1](text) for name, text in filled.items()}


def node_edit_payload(node: Mapping[str, Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """Body for ``PUT /api/node/{id}`` with only the edited fields; ``{}`` when nothing changed."""
    for name, label in _REQUIRED:
        if name in ("name", "address") and not form_text(values, name):
            raise ValueError(f"{label} نود نمی‌تواند خالی باشد")
    shown = node_form_values(node)
    payload: dict[str, Any] = {}
    for name, (field, read) in _FIELDS.items():
        text = form_text(values, name)
        if text and text != shown.get(name):
            payload[field] = read(text)
    if FINGERPRINT in values and shown.get(FINGERPRINT) and not form_text(values, FINGERPRINT):
        payload[FINGERPRINT] = None
    return {field: value for field, value in payload.items() if value != node.get(field)}
