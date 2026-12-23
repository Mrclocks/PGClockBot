"""Tell a reseller applicant that their application was approved (with login details) or rejected."""

from __future__ import annotations

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services.formatting import format_toman
from app.services.payer_notify import notify_payer
from app.services.resellers import format_credentials_message
from app.services.support_button import support_markup

APPROVED_TITLE = "✅ درخواست نمایندگی تأیید شد"
REJECTED_TITLE = "❌ درخواست نمایندگی رد شد"
REJECTED_TEXT = "❌ درخواست نمایندگی شما رد شد.\nدر صورت نیاز با پشتیبانی در ارتباط باشید."
# Queued instead of the login details when the first send fails: the retry queue is stored in plain text,
# so a password must never go there.
CREDENTIALS_RETRY_TEXT = (
    "درخواست نمایندگی شما تأیید شد، ولی ارسال اطلاعات ورود ناموفق بود. "
    "برای دریافت آن با پشتیبانی در ارتباط باشید."
)

CREDENTIALS_SENT_NOTE = "اطلاعات ورود ارسال شد."
CREDENTIALS_NOT_SENT_NOTE = "ارسال اطلاعات ورود در تلگرام ناموفق بود؛ متقاضی باید از پشتیبانی بگیرد."


def credentials_delivery_note(delivered: bool) -> str:
    """What the reviewing admin is told about the login-details message."""
    return CREDENTIALS_SENT_NOTE if delivered else CREDENTIALS_NOT_SENT_NOTE


async def tell_applicant_approved(
    session: AsyncSession, user_id: int, creds: dict, *, bot: Bot | None = None
) -> bool:
    """Send the new reseller their login details; True when Telegram accepted the message."""
    return await notify_payer(
        session,
        user_id,
        title=APPROVED_TITLE,
        body=format_credentials_message(creds),
        send_kw={"parse_mode": "HTML"},
        shop_id=None,
        bot=bot,
        retry_body=CREDENTIALS_RETRY_TEXT,
    )


def rejection_note(refunded: int) -> str:
    """What the reviewing admin is told about the fee; empty when nothing had been paid."""
    return f"{format_toman(refunded, get_settings().currency)} به کیف پول متقاضی برگشت." if refunded else ""


async def tell_applicant_rejected(
    session: AsyncSession, user_id: int, *, refunded: int = 0, bot: Bot | None = None
) -> bool:
    """Tell the applicant their application was rejected and what came back, with the support button."""
    body = REJECTED_TEXT
    if refunded:
        body += f"\n💰 {format_toman(refunded, get_settings().currency)} به کیف پول شما برگشت."
    return await notify_payer(
        session,
        user_id,
        title=REJECTED_TITLE,
        body=body,
        send_kw={"parse_mode": "HTML"},
        shop_id=None,
        reply_markup=support_markup(),
        bot=bot,
    )
