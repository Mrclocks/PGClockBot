"""How the old bots name their ways of paying, in this panel's own payment methods."""

from __future__ import annotations

from app.db.models import PaymentMethod

_BY_NAME = {
    "cart to cart": PaymentMethod.CARD,
    "variza": PaymentMethod.CARD,
    "arze digital offline": PaymentMethod.CRYPTO,
    "nowpayment": PaymentMethod.CRYPTO,
    "plisio": PaymentMethod.CRYPTO,
    "digitaltron": PaymentMethod.CRYPTO,
    "star telegram": PaymentMethod.STARS,
}


def payment_method(name: str) -> str:
    """Every other name in Mirza and Faoxima is an online gateway."""
    return _BY_NAME.get(name.strip().lower(), PaymentMethod.PSP).value
