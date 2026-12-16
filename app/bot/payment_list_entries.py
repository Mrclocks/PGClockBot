"""Payment settings whose main screen is a list: cards, payment links, crypto wallets, API gateways.

Their settings button opens the list itself, with «➕ افزودن» at the bottom, and the list links
to the method's few general settings (help text, button text), whose «بازگشت» returns to the
list. The same subsection ids exist in the owner (``adm``) and shop (``res``) settings.
"""

from __future__ import annotations

PAY_SECTION = "pay"
# Subsection id -> list callback, with ``{a}`` the audience: ``a`` owner, ``r`` shop.
_LIST_CALLBACKS = {
    "card": "pde:{a}:c:l",
    "gateway": "pde:{a}:g:l",
    "crypto": "pde:{a}:w:l",
    "psp": "pge:{a}:l",
}
_AUDIENCE = {"adm": "a", "res": "r"}


def list_callback(prefix: str, sec_id: str, sub_id: str) -> str | None:
    """The list a settings subsection opens, or None for an ordinary field list."""
    template = _LIST_CALLBACKS.get(sub_id) if sec_id == PAY_SECTION else None
    audience = _AUDIENCE.get(prefix)
    return template.format(a=audience) if template and audience else None


def sub_entry_callback(prefix: str, sec_id: str, sub_id: str) -> str:
    """What a subsection button in a settings section opens."""
    return list_callback(prefix, sec_id, sub_id) or f"{prefix}:st:sub:{sec_id}:{sub_id}"
