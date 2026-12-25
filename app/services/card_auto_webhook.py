"""The address a card-confirmation service calls when a transfer arrives («تأیید خودکار کارت به کارت»)."""

from __future__ import annotations

from app.services.public_https import https_public_base


def webhook_url(shop_id: int | None) -> str:
    """The address of one shop (``None`` = the platform); only its path while the panel has no public https address."""
    owner = "platform" if shop_id is None else f"shop/{int(shop_id)}"
    return f"{https_public_base()}/payments/settlement/card-auto/{owner}/webhook"
