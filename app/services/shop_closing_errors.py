"""Why a representative was not removed; apart from ``shop_closing`` so the modules it uses can raise it."""

from __future__ import annotations

# Settings rows ``shop_closing:<shop id>``: what a closing in progress has to put back or settle.
CLOSING_KEY = "shop_closing:"


class ShopNotClosed(ValueError):
    """The representative was not removed; the message says why and is safe to show."""
