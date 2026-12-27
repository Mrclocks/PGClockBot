"""The two addresses every representative is sent: their setting keys, names and the rule for a typed one.

Free of database imports, so the web page, the bot settings and the value rules share it.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlsplit

from app.config import normalize_pg_base_url

PANEL_KEY = "reseller_panel_base_url"
PG_PANEL_KEY = "reseller_pg_panel_base_url"
BOT_FIELDS: list[tuple[str, str, str]] = [
    (PANEL_KEY, "آدرس وب‌پنل ربات", "text"), (PG_PANEL_KEY, "آدرس پنل پاسارگارد", "text"),
]
MAX_LENGTH = 300
DEFAULT_LABEL = "پیش‌فرض"
ADDRESS_HINT = "نشانی کامل را بفرستید، مثل <code>https://panel.example.com</code>"
BAD_ADDRESS = "نشانی درست نیست؛ مثل https://panel.example.com بنویسید"


def _checked(raw: str) -> str:
    """``raw`` with its scheme, or ``ValueError`` when a representative could not open it."""
    text = raw.strip().rstrip("/")
    if not text:
        return ""
    if "://" not in text:
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        host, _port = parts.hostname or "", parts.port
    except ValueError:
        raise ValueError(BAD_ADDRESS) from None
    is_link = parts.scheme in {"http", "https"} and ("." in host or ":" in host or host == "localhost")
    if not is_link or "@" in parts.netloc or len(text) > MAX_LENGTH or any(ch.isspace() or ch in "<>\"'" for ch in text):
        raise ValueError(BAD_ADDRESS)
    return text


def clean_panel_address(raw: str) -> str:
    return _checked(raw)


def clean_pg_panel_address(raw: str) -> str:
    return normalize_pg_base_url(_checked(raw))


ADDRESS_NORMALIZERS: dict[str, Callable[[str], str]] = {
    PANEL_KEY: clean_panel_address, PG_PANEL_KEY: clean_pg_panel_address,
}
