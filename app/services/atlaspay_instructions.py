"""Buyer-facing AtlasPay instructions shared by Telegram and wallet top-ups."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.db.models import PaymentSettlement
from app.services.payment_providers.atlaspay import deadline, receipt_link, saved_order
from app.services.payment_providers.base import Card

FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


@dataclass(frozen=True)
class Instructions:
    text: str = field(repr=False)
    receipt: str = field(repr=False)
    can_pay: bool
    total: int | None = None
    card_number: str | None = field(default=None, repr=False)


def instructions(row: PaymentSettlement, card: Card | None = None) -> Instructions:
    saved = saved_order(row.provider_payload)
    expires = deadline(saved.get("deadline"))
    if not expires or expires <= datetime.now(timezone.utc):
        return Instructions(
            "مهلت پرداخت تمام شده است. واریز نکنید. اگر پرداخت کرده‌اید، وضعیت را بررسی کنید یا با پشتیبانی تماس بگیرید.",
            "",
            False,
        )
    receipt = receipt_link(saved.get("receipt"), str(row.external_ref))
    local = expires.astimezone(ZoneInfo("Asia/Tehran"))
    lines = [
        "مبلغ را گرد نکنید و کارمزد جداگانه اضافه نکنید.",
        f"مهلت پرداخت تا {local:%H:%M} به وقت تهران".translate(FA_DIGITS),
    ]
    if card:
        if card.holder:
            lines.append(f"به نام: {card.holder}")
        if card.bank:
            lines.append(f"بانک: {card.bank}")
    else:
        lines.append("شماره کارت را در صفحهٔ پرداخت اطلس‌پی ببینید.")
    if receipt:
        lines.append(
            "اگر تا ۲ دقیقه پس از واریز تأیید نشد، با همین حساب تلگرام از «📎 ارسال رسید» تصویر رسید را در ربات اطلس‌پی بفرستید. هر سفارش فقط یک رسید می‌پذیرد."
        )
    lines.append(f"کد پیگیری: {saved['tracking']}")
    return Instructions("\n".join(lines), receipt, True, saved["total"], card.number if card else None)
