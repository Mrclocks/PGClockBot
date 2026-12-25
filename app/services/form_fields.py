"""Read the fields of a submitted form that several admin forms share."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.numbers import parse_int

MAX_MONEY = 2_000_000_000


def amount_field(
    form: Mapping[str, Any], key: str, *, label: str, upper: int = MAX_MONEY, optional: bool = False
) -> int | None:
    """A whole number from 0 to ``upper``; an empty field is 0, or None when it is ``optional``."""
    raw = str(form.get(key) or "").strip()
    if not raw:
        return None if optional else 0
    try:
        value = parse_int(raw)
    except ValueError:
        raise ValueError(f"«{label}» باید عدد باشد") from None
    if value < 0 or value > upper:
        raise ValueError(f"«{label}» خارج از محدودهٔ مجاز است")
    return value


def form_values(form: object, key: str) -> list[str]:
    """Every value sent under ``key``, from a real form or a plain dict."""
    if hasattr(form, "getlist"):
        return [str(v) for v in form.getlist(key)]
    raw = form.get(key) if hasattr(form, "get") else None
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(v) for v in raw]
    return [str(raw)]
