"""The CardPay payment screen shared by orders and wallet top-ups."""

from __future__ import annotations

import logging

from aiogram.types import InlineKeyboardButton

from app.services.cardpay_settlement import CardPayCheckout
from app.services.formatting import format_message, format_toman
from app.services.message_variables import DOMAIN_PAYMENT, render_message_template
from app.services.payment_providers.bezanbecard import format_unique_rial
from app.services.rich_text import rich_plain_text, rich_setting_html

logger = logging.getLogger(__name__)

TITLE = "💳 کارت‌به‌کارت خودکار"
PAY_BUTTON = "💳 ورود به صفحهٔ پرداخت"
CHECK_PREFIX = "cpchk:"
CHECK_BUTTON = "🔄 بررسی پرداخت"
# The unique amount is Rial and its last digits identify the payment; say so plainly.
RIAL_NOTE = "⚠️ مبلغ بالا به <b>ریال</b> است. دقیقاً همین عدد را واریز کنید، نه رُند شده‌اش."
AUTO_NOTE = "شمارهٔ کارت مقصد در صفحهٔ پرداخت است. بعد از واریز، تأیید و تحویل خودکار انجام می‌شود."


def checkout_text(
    ui: dict,
    checkout: CardPayCheckout,
    *,
    amount_toman: int,
    currency: str,
    order_id: int,
    payment_id: int,
) -> str:
    amount = format_toman(amount_toman, currency)
    unique = format_unique_rial(checkout.payable_rial)
    fallback = f"مبلغ: <b>{amount}</b>\nمبلغ دقیق واریز: <b>{unique}</b>"
    try:
        body = render_message_template(
            rich_setting_html(ui.get("cardpay_pay_text")),
            domain=DOMAIN_PAYMENT,
            amount=amount,
            unique_amount=unique,
            order_id=order_id,
            payment_id=payment_id,
            shop_title=rich_plain_text(ui.get("shop_title")),
        )
    except ValueError:
        logger.warning("cardpay_pay_text could not be rendered; using the built-in text", exc_info=True)
        body = ""
    return format_message(TITLE, f"{body.strip() or fallback}\n\n{RIAL_NOTE}\n{AUTO_NOTE}\n\n(پرداخت #{payment_id})")


def checkout_rows(checkout: CardPayCheckout) -> list[list[InlineKeyboardButton]]:
    return [
        [InlineKeyboardButton(text=PAY_BUTTON, url=checkout.payment_url)],
        [InlineKeyboardButton(text=CHECK_BUTTON, callback_data=f"{CHECK_PREFIX}{int(checkout.settlement_id)}")],
    ]
