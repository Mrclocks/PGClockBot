"""Creating a PasarGuard host, and editing one without losing the settings the form does not show.

``PUT /api/host/{id}`` replaces the whole host: a field left out of the request is reset. An edit
therefore starts from the host as PasarGuard returned it and lays the changed fields on top.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.services.numbers import parse_int
from app.services.pg_form_numbers import MAX_PORT, PORT_MSG, bounded_int, form_text

MAX_INT = 2**31 - 1
TEXT_MAX = 256
LIST_TEXT_MAX = 1000
# Posted by the full form, so an unticked box is told apart from a form without one.
FULL_FORM_MARKER = "full_form"

SECURITIES = {"inbound_default": "پیش‌فرض اینباند", "none": "بدون رمز", "tls": "TLS"}
ALPN = ("h3", "h2", "http/1.1")
FINGERPRINTS = ("chrome", "firefox", "safari", "ios", "android", "edge", "360", "qq", "random", "randomized",
                "randomizednoalpn", "unsafe")
XHTTP_MODES = ("auto", "packet-up", "stream-up", "stream-one")
USER_STATUSES = {"active": "فعال", "on_hold": "در انتظار اتصال", "limited": "محدود", "expired": "منقضی",
                 "disabled": "غیرفعال"}

ADDRESS_MSG = "آدرس هاست الزامی است"
REMARK_MSG = "عنوان هاست را وارد کنید"
PRIORITY_MSG = "اولویت نامعتبر است"
HEARTBEAT_MSG = "فاصلهٔ ضربان وب‌سوکت نامعتبر است"
CHOICE_MSG = "یکی از گزینه‌های انتخاب‌شده نامعتبر است"
LENGTH_MSG = "یکی از متن‌ها بیش از حد بلند است"
DROP_INVALID_LABEL = "پاک شدن تنظیم‌های نامعتبر"

# PasarGuard 6 names here the stored settings it no longer accepts. It answers them as empty, so writing the host
# back erases them.
INVALID_SETTINGS = "invalid_settings"
# Ticked by the operator to save such a host anyway.
DROP_INVALID_MARKER = "drop_invalid_settings"
INVALID_SETTING_LABELS = {
    "final_mask_settings": "FinalMask", "mux_settings": "Mux", "transport_settings": "ترابری",
    "fragment_settings": "Fragment", "wireguard_overrides": "WireGuard", "http_headers": "هدرهای HTTP",
    "remark": "عنوان", "address": "آدرس", "port": "پورت", "sni": "SNI", "host": "Host", "path": "Path",
    "alpn": "ALPN", "security": "رمزنگاری", "fingerprint": "اثر انگشت TLS", "status": "نمایش برای کاربران",
}

# PasarGuard answers with these names but reads the other ones.
_XRAY_MUX_WRITE_NAMES = {"xudpConcurrency": "xudp_concurrency", "xudpProxyUDP443": "xudp_proxy_udp_443"}


def _writable_mux(mux: Any) -> Any:
    xray = mux.get("xray") if isinstance(mux, Mapping) else None
    if not isinstance(xray, Mapping):
        return mux
    return {**mux, "xray": {_XRAY_MUX_WRITE_NAMES.get(key, key): value for key, value in xray.items()}}


def invalid_setting_names(host: Mapping[str, Any]) -> tuple[str, ...]:
    """What the form calls the settings PasarGuard refused to read; empty before PasarGuard 6."""
    names = host.get(INVALID_SETTINGS)
    return tuple(INVALID_SETTING_LABELS.get(str(name), str(name)) for name in names) if isinstance(names, list) else ()


def invalid_settings_text(names: Iterable[str]) -> str:
    return (f"پاسارگارد این تنظیم‌های ذخیره‌شدهٔ هاست را نمی‌پذیرد و خالی نشان می‌دهد: {'، '.join(names)}. "
            "با ذخیره، مقدار قبلی آن‌ها برای همیشه پاک می‌شود.")


def assert_may_drop_invalid(form: Mapping[str, Any], host: Mapping[str, Any]) -> None:
    """Refuse to erase settings nobody agreed to lose; the host is read again on save, so the check is current."""
    names = invalid_setting_names(host)
    if names and not form.get(DROP_INVALID_MARKER):
        raise ValueError(f"{invalid_settings_text(names)} اگر می‌پذیرید، «{DROP_INVALID_LABEL}» را روشن کنید.")


def host_edit_payload(current: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """The full host to send back: ``current`` with ``changes`` on top."""
    payload = {key: value for key, value in current.items() if key not in ("id", INVALID_SETTINGS)}
    if "mux_settings" in payload:
        payload["mux_settings"] = _writable_mux(payload["mux_settings"])
    payload.update(changes)
    return payload


@dataclass(frozen=True, slots=True)
class HostValues:
    """What the form shows; the defaults are those of a new host."""

    remark: str = ""
    addresses: tuple[str, ...] = ()
    port: str = ""
    priority: str = "0"
    inbound_tag: str = ""
    statuses: frozenset[str] = frozenset()
    sni: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()
    path: str = ""
    security: str = "inbound_default"
    alpn: frozenset[str] = frozenset()
    fingerprint: str = ""
    switches: Mapping[str, bool] = field(default_factory=dict)
    xhttp_mode: str = ""
    grpc_multi_mode: bool = False
    websocket_heartbeat: str = ""
    tcp_header: str = "none"
    invalid_settings: tuple[str, ...] = ()


SWITCHES = ("allowinsecure", "use_sni_as_host", "random_user_agent")


def _items(value: Any) -> tuple[str, ...]:
    """A PasarGuard set, sorted because it arrives in no fixed order; some versions answer with one text."""
    if isinstance(value, str):
        return tuple(split_items(value))
    return tuple(sorted(str(item) for item in value or ()))


def split_items(text: str) -> list[str]:
    return list(dict.fromkeys(part.strip() for part in text.replace("؛", ",").split(",") if part.strip()))


def _transport(host: Mapping[str, Any], kind: str) -> Mapping[str, Any]:
    transport = host.get("transport_settings")
    settings = transport.get(kind) if isinstance(transport, Mapping) else None
    return settings if isinstance(settings, Mapping) else {}


def _number(value: Any) -> str:
    return "" if value is None else str(value)


def host_values(host: Mapping[str, Any]) -> HostValues:
    return HostValues(
        remark=str(host.get("remark") or ""),
        addresses=_items(host.get("address")),
        port=_number(host.get("port")),
        priority=_number(host.get("priority") or 0),
        inbound_tag=str(host.get("inbound_tag") or ""),
        statuses=frozenset(_items(host.get("status"))),
        sni=_items(host.get("sni")),
        hosts=_items(host.get("host")),
        path=str(host.get("path") or ""),
        security=str(host.get("security") or "inbound_default"),
        alpn=frozenset(_items(host.get("alpn"))),
        fingerprint=str(host.get("fingerprint") or ""),
        switches={name: bool(host.get(name)) for name in SWITCHES},
        xhttp_mode=str(_transport(host, "xhttp_settings").get("mode") or ""),
        grpc_multi_mode=bool(_transport(host, "grpc_settings").get("multi_mode")),
        websocket_heartbeat=_number(_transport(host, "websocket_settings").get("heartbeatPeriod")),
        tcp_header=str(_transport(host, "tcp_settings").get("header") or "none"),
        invalid_settings=invalid_setting_names(host),
    )


def _text(form: Mapping[str, Any], key: str, limit: int = TEXT_MAX) -> str:
    text = form_text(form, key)
    if len(text) > limit:
        raise ValueError(LENGTH_MSG)
    return text


def _optional_int(text: str, *, low: int, high: int, message: str) -> int | None:
    return bounded_int(text, low=low, high=high, message=message) if text else None


def _choice(text: str, choices: Iterable[str]) -> str:
    if text not in choices:
        raise ValueError(CHOICE_MSG)
    return text


def _ticked(form: Mapping[str, Any], prefix: str, choices: Iterable[str]) -> list[str]:
    return [choice for choice in choices if form.get(f"{prefix}{choice}")]


def _basic_terms(form: Mapping[str, Any]) -> dict[str, Any]:
    remark = _text(form, "remark")
    addresses = split_items(str(form.get("address") or ""))
    if not remark:
        raise ValueError(REMARK_MSG)
    if not addresses:
        raise ValueError(ADDRESS_MSG)
    if len(",".join(addresses)) > TEXT_MAX:
        raise ValueError(LENGTH_MSG)
    try:
        priority = parse_int(_text(form, "priority") or "0")
    except (ValueError, OverflowError):
        raise ValueError(PRIORITY_MSG) from None
    if abs(priority) > MAX_INT:
        raise ValueError(PRIORITY_MSG)
    return {
        "remark": remark, "address": addresses, "inbound_tag": _text(form, "inbound_tag"), "priority": priority,
        "port": _optional_int(_text(form, "port"), low=1, high=MAX_PORT, message=PORT_MSG),
    }


def _connection_terms(form: Mapping[str, Any], shown: HostValues) -> dict[str, Any]:
    """Who sees the host and how they reach it; only what differs from ``shown``."""
    terms: dict[str, Any] = {}
    for name, key, current in (("sni", "sni", shown.sni), ("http_host", "host", shown.hosts)):
        items = split_items(_text(form, name, LIST_TEXT_MAX))
        if set(items) != set(current):
            terms[key] = items
    path = _text(form, "path")
    if path != shown.path:
        terms["path"] = path or None
    for name, choices, current in (
        ("security", SECURITIES, shown.security), ("fingerprint", ("", *FINGERPRINTS), shown.fingerprint)
    ):
        value = _text(form, name)
        if value != current:
            terms[name] = _choice(value, choices)
    for name, prefix, choices, chosen in (
        ("alpn", "alpn_", ALPN, shown.alpn), ("status", "status_", USER_STATUSES, shown.statuses)
    ):
        ticked = _ticked(form, prefix, choices)
        if set(ticked) != chosen:
            terms[name] = ticked
    for name in SWITCHES:
        if bool(form.get(name)) != shown.switches.get(name, False):
            terms[name] = bool(form.get(name))
    return terms


def _transport_changes(form: Mapping[str, Any], shown: HostValues) -> dict[str, dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    mode = _text(form, "xhttp_mode")
    if mode != shown.xhttp_mode:
        changes["xhttp_settings"] = {"mode": _choice(mode, ("", *XHTTP_MODES)) or None}
    if bool(form.get("grpc_multi_mode")) != shown.grpc_multi_mode:
        changes["grpc_settings"] = {"multi_mode": not shown.grpc_multi_mode}
    heartbeat = _text(form, "websocket_heartbeat")
    if heartbeat != shown.websocket_heartbeat:
        changes["websocket_settings"] = {
            "heartbeatPeriod": _optional_int(heartbeat, low=0, high=MAX_INT, message=HEARTBEAT_MSG)
        }
    header = "http" if form.get("tcp_http_header") else "none"
    if header != shown.tcp_header:
        changes["tcp_settings"] = {"header": header}
    return changes


def host_changes(form: Mapping[str, Any], host: Mapping[str, Any]) -> dict[str, Any]:
    """The posted fields to lay on top of ``host`` (empty for a new one); ``ValueError`` for a wrong value."""
    terms = _basic_terms(form)
    if FULL_FORM_MARKER not in form:
        return terms
    shown = host_values(host)
    terms.update(_connection_terms(form, shown))
    transport = _transport_changes(form, shown)
    if transport:
        merged = {kind: {**_transport(host, kind), **settings} for kind, settings in transport.items()}
        terms["transport_settings"] = {**(host.get("transport_settings") or {}), **merged}
    return terms


def host_create_payload(form: Mapping[str, Any]) -> dict[str, Any]:
    payload = {**host_changes(form, {}), "is_disabled": False}
    if payload["port"] is None:
        del payload["port"]
    return payload
