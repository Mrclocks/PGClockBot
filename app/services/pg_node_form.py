"""The bodies for creating and editing a PasarGuard node, checked before they are sent.

Creating is shared by the web form and the bot, so both ask for what ``POST /api/node`` requires.
Editing sends only what changed: PasarGuard restarts a node whose core or keep-alive is written.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from app.services.numbers import normalize_number_text, parse_float, parse_int

CONNECTION_TYPES = ("grpc", "rest")
# PasarGuard has no default for it; this is the value of its own form.
DEFAULT_KEEP_ALIVE_SECONDS = 60
MAX_PORT = 65535
MAX_KEEP_ALIVE_SECONDS = 86400
MAX_COEFFICIENT = 1000
BYTES_PER_GB = 1024**3
MAX_BYTES = 2**63 - 1

PORT_MSG = "پورت باید بین ۱ تا ۶۵۵۳۵ باشد"
CORE_MSG = "شناسهٔ هسته نامعتبر است"
CONNECTION_MSG = "نوع اتصال نود نامعتبر است"
KEEP_ALIVE_MSG = "زمان زنده نگه‌داشتن باید بین ۰ تا ۸۶۴۰۰ ثانیه باشد"
COEFFICIENT_MSG = "ضریب مصرف باید بین ۰ تا ۱۰۰۰ باشد"
DATA_LIMIT_MSG = "سقف مصرف نامعتبر است"
RESET_STRATEGY_MSG = "دورهٔ ریست نامعتبر است"

# PasarGuard's reset periods with the words the panel shows for them.
RESET_STRATEGIES = {
    "no_reset": "بدون ریست",
    "day": "روزانه",
    "week": "هفتگی",
    "month": "ماهانه",
    "year": "سالانه",
}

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
    try:
        gigabytes = parse_float(text)
    except ValueError:
        raise ValueError(DATA_LIMIT_MSG) from None
    if not 0 <= gigabytes * BYTES_PER_GB <= MAX_BYTES:
        raise ValueError(DATA_LIMIT_MSG)
    return int(gigabytes * BYTES_PER_GB)


def _reset_strategy(text: str) -> str:
    if text not in RESET_STRATEGIES:
        raise ValueError(RESET_STRATEGY_MSG)
    return text


def _port(text: str) -> int:
    return _bounded_int(text, low=1, high=MAX_PORT, message=PORT_MSG)


def _core_id(text: str) -> int:
    return _bounded_int(text, low=1, high=2**31 - 1, message=CORE_MSG)


def _keep_alive(text: str) -> int:
    return _bounded_int(text, low=0, high=MAX_KEEP_ALIVE_SECONDS, message=KEEP_ALIVE_MSG)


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
    "data_limit_reset_strategy": ("data_limit_reset_strategy", _reset_strategy),
    "api_key": ("api_key", str),
    "server_ca": ("server_ca", str),
}
# Never shown back: the page only offers to replace them.
SECRET_FIELDS = ("api_key", "server_ca")


def _number_text(value: Any) -> str:
    return f"{float(value or 0):.2f}".rstrip("0").rstrip(".") or "0"


def node_form_values(node: Mapping[str, Any]) -> dict[str, str]:
    """What the edit form shows for ``node``; the key and the certificate are left out."""
    values = {
        name: str(node.get(field) if node.get(field) is not None else "")
        for name, (field, _read) in _FIELDS.items()
        if name not in SECRET_FIELDS
    }
    coefficient = node.get("usage_coefficient")
    values["usage_coefficient"] = f"{float(1 if coefficient is None else coefficient):g}"
    values["data_limit_gb"] = _number_text(int(node.get("data_limit") or 0) / BYTES_PER_GB)
    values["data_limit_reset_strategy"] = values["data_limit_reset_strategy"] or "no_reset"
    return values


def new_node_values() -> dict[str, str]:
    """What the create form starts with."""
    return {**node_form_values({}), "connection_type": CONNECTION_TYPES[0], "port": "62050", "api_port": "62051",
            "keep_alive": str(DEFAULT_KEEP_ALIVE_SECONDS)}


def node_create_payload(values: Mapping[str, Any]) -> dict[str, Any]:
    """Body for ``POST /api/node``; raises ``ValueError`` with a Persian message."""
    missing = missing_node_fields(values)
    if missing:
        raise ValueError(f"برای ساخت نود این موارد لازم است: {'، '.join(missing)}")
    filled = {name: _text(values, name) for name in _FIELDS if _text(values, name)}
    filled.setdefault("connection_type", CONNECTION_TYPES[0])
    filled.setdefault("keep_alive", str(DEFAULT_KEEP_ALIVE_SECONDS))
    return {_FIELDS[name][0]: _FIELDS[name][1](text) for name, text in filled.items()}


def node_edit_payload(node: Mapping[str, Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """Body for ``PUT /api/node/{id}`` with only the edited fields; ``{}`` when nothing changed."""
    for name, label in _REQUIRED:
        if name in ("name", "address") and not _text(values, name):
            raise ValueError(f"{label} نود نمی‌تواند خالی باشد")
    shown = node_form_values(node)
    payload: dict[str, Any] = {}
    for name, (field, read) in _FIELDS.items():
        text = _text(values, name)
        if text and text != shown.get(name):
            payload[field] = read(text)
    return {field: value for field, value in payload.items() if value != node.get(field)}
