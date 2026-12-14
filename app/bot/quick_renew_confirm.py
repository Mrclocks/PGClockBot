"""The confirm step of «🔄 تمدید سریع» on the admin and shop customer cards.

The first tap only names the service and plan the renewal would use; the second tap renews that
service, carried in the callback, so the confirmed service is the one renewed even if another
service became the most urgent in between. Quick renew starts a fresh period from now, so a
repeated confirm sets the same expiry again instead of adding time.
"""

from __future__ import annotations

import html
import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import keyboards as kb
from app.services.numbers import to_fa_digits
from app.services.users_quick import QuickRenewTarget

CONFIRM_LABEL = "✅ بله، تمدید شود"
UNLIMITED = "نامحدود"
_CONFIRM_TAIL = re.compile(r":(\d{1,10}):(\d{1,10})$")


def quick_renew_confirm_text(target: QuickRenewTarget) -> str:
    """Telegram HTML naming the service, the plan and what the renewal changes; names escaped."""
    days = f"{to_fa_digits(target.days)} روز" if target.days > 0 else UNLIMITED
    gb = target.data_limit_gb
    volume = f"{to_fa_digits(f'{gb:g}')} گیگ" if gb else UNLIMITED
    plan = html.escape(target.plan_name or "—")
    return (
        "🔄 <b>تمدید سریع</b>\n\n"
        f"سرویس: <code>{html.escape(target.service_name)}</code>\n"
        f"پلن: {plan} ({days} · {volume})\n\n"
        "دورهٔ تازه از همین لحظه شروع می‌شود و مصرف سرویس صفر می‌شود.\n"
        "تمدید انجام شود؟"
    )


def quick_renew_confirm_markup(*, confirm_callback: str, back_callback: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=CONFIRM_LABEL, callback_data=confirm_callback, style="success")],
            [kb.back_button(None, back_callback)],
        ]
    )


def confirmed_ids(data: str | None) -> tuple[int, int] | None:
    """(customer id, service id) at the end of a confirm callback, or None when it is malformed."""
    match = _CONFIRM_TAIL.search(data or "")
    return (int(match.group(1)), int(match.group(2))) if match else None
