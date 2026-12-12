"""How and when a service was last used, as the panel reports it, for the customer and for staff.

PasarGuard reports the last connection, the last subscription update and the client that fetched the
subscription; the first connection is the moment PGClockBot saw an on-hold service start
(``first_connect.py``). Every row is plain, unescaped text: the client name comes from the customer's
device and must be escaped where it is shown.
"""
from __future__ import annotations

import html
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.services.cancellation_snapshot import clean_client, moment_label
from app.services.formatting import kv_line
from app.services.panel_values import panel_time

# Panel info key a caller adds from ``UserService.first_connected_at``; the panel never sends it.
FIRST_CONNECTED_KEY = "first_connected_at"
ONLINE = "online"
SUB_UPDATED = "sub_updated"
CLIENT = "client"
FIRST_CONNECTED = "first_connected"
NOT_CONNECTED_LABEL = "هنوز وصل نشده"
# Staff see why there is no app or update yet: the customer never added the link to an app.
SUB_NOT_FETCHED_LABEL = "لینک هنوز دریافت نشده"
# Longest raw client text shown when the name is not one the table below knows.
CLIENT_DISPLAY_LENGTH = 40

# Checked in order: a name that contains another (``v2rayNG`` / ``v2rayN``) comes first.
_CLIENT_NAMES: tuple[tuple[str, str], ...] = (
    ("v2rayng", "v2rayNG"),
    ("v2rayn", "v2rayN"),
    ("hiddify", "Hiddify"),
    ("streisand", "Streisand"),
    ("nekobox", "NekoBox"),
    ("nekoray", "NekoRay"),
    ("sing-box", "sing-box"),
    ("singbox", "sing-box"),
    ("mihomo", "Clash Meta"),
    ("clash", "Clash"),
    ("shadowrocket", "Shadowrocket"),
    ("foxray", "FoXray"),
    ("v2box", "V2Box"),
    ("happ", "Happ"),
    ("karing", "Karing"),
    ("v2raytun", "v2RayTun"),
)
_CLIENT_PATTERNS = tuple((re.compile(rf"(?<![a-z0-9]){re.escape(key)}"), name) for key, name in _CLIENT_NAMES)


@dataclass(frozen=True, slots=True)
class ConnectionRow:
    """One row; ``key`` names the fact, ``verbatim`` marks text from the customer's device, shown as code."""

    key: str
    emoji: str
    label: str
    value: str
    verbatim: bool = False


def client_label(user_agent: Any) -> str | None:
    """A readable app name for the subscription client, or its cleaned text when the app is unknown."""
    text = clean_client(user_agent)
    if text is None:
        return None
    lowered = text.lower()
    for pattern, name in _CLIENT_PATTERNS:
        if pattern.search(lowered):
            return name
    return text[:CLIENT_DISPLAY_LENGTH]


def with_first_connection(info: dict[str, Any], service: Any) -> dict[str, Any]:
    """``info`` with the first connection PGClockBot recorded for ``service``, for display only."""
    moment = getattr(service, "first_connected_at", None)
    if not isinstance(moment, datetime):
        return info
    return {**info, FIRST_CONNECTED_KEY: moment}


def connection_rows(
    info: Mapping[str, Any] | None, *, now: datetime | None = None, show_unfetched: bool = False
) -> list[ConnectionRow]:
    """The connection rows the panel answer supports; none when the panel did not answer.

    ``show_unfetched`` (staff views) keeps the subscription row when the panel reports that the link was
    never fetched, so staff can tell a customer who never added it from one who is offline.
    """
    if not info or info.get("error") == "upstream_unavailable":
        return []
    now = now or datetime.now(timezone.utc)
    rows: list[ConnectionRow] = []
    if "online_at" in info:
        online = panel_time(info.get("online_at"))
        rows.append(ConnectionRow(ONLINE, "🔌", "آخرین اتصال", moment_label(online, now) if online else NOT_CONNECTED_LABEL))
    sub_updated = panel_time(info.get("sub_updated_at"))
    if sub_updated is not None:
        rows.append(ConnectionRow(SUB_UPDATED, "🔄", "آخرین آپدیت اشتراک", moment_label(sub_updated, now)))
    elif show_unfetched and "sub_updated_at" in info:
        rows.append(ConnectionRow(SUB_UPDATED, "🔄", "آخرین آپدیت اشتراک", SUB_NOT_FETCHED_LABEL))
    client = client_label(info.get("sub_last_user_agent"))
    if client:
        rows.append(ConnectionRow(CLIENT, "📱", "برنامه", client, verbatim=True))
    first = panel_time(info.get(FIRST_CONNECTED_KEY))
    if first is not None:
        rows.append(ConnectionRow(FIRST_CONNECTED, "🟢", "اولین اتصال", moment_label(first, now)))
    return rows


def connection_lines_html(rows: list[ConnectionRow]) -> list[str]:
    """Telegram HTML lines for ``rows``, every value escaped."""
    return [
        kv_line(row.emoji, row.label, f"<code>{html.escape(row.value)}</code>" if row.verbatim else html.escape(row.value))
        for row in rows
    ]


def connection_payload(info: Mapping[str, Any] | None) -> dict[str, str | None]:
    """The Mini App fields: times as ISO strings for the browser to format, the client as plain text."""
    if not info or info.get("error") == "upstream_unavailable":
        return {"sub_updated_at": None, "client_app": None, FIRST_CONNECTED_KEY: None}
    sub_updated = panel_time(info.get("sub_updated_at"))
    first = panel_time(info.get(FIRST_CONNECTED_KEY))
    return {
        "sub_updated_at": sub_updated.isoformat() if sub_updated else None,
        "client_app": client_label(info.get("sub_last_user_agent")),
        FIRST_CONNECTED_KEY: first.isoformat() if first else None,
    }
