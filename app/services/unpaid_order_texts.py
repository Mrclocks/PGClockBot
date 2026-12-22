"""The customer notice about a purchase that was left unpaid; apart from the job so the notice sender can import it."""

from __future__ import annotations

UNPAID_ACTION = "order_unpaid"
UNPAID_TEXT = (
    "🧾 <b>خرید شما هنوز پرداخت نشده است</b>\n"
    "سفارش <code>{name}</code> ثبت شده و منتظر پرداخت است. با دکمهٔ زیر می‌توانید ادامه دهید؛ "
    "اگر دیگر آن را نمی‌خواهید، همان‌جا لغوش کنید."
)


def order_name(order_id: int) -> str:
    return f"#{int(order_id)}"


def order_id_of(name: str) -> int | None:
    """The order a notice is about, from the name ``order_name`` gave it."""
    digits = (name or "").removeprefix("#")
    return int(digits) if digits.isascii() and digits.isdigit() else None
