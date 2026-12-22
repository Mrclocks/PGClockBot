"""The texts of a bulk queue clear (``receipt_queue_clear``): the customer notice and the note left on the
payment; kept apart so they can be imported without the order services."""

from __future__ import annotations

CLEAR_NOTE = "پاکسازی گروهی صف رسید"
REJECTED_ACTION = "receipt_cleared"
REJECTED_TEXT = (
    "❌ <b>رسید پرداخت شما رد شد</b>\n"
    "رسید پرداخت <code>{name}</code> بررسی و رد شد. "
    "اگر مبلغ را واریز کرده‌اید، از دکمهٔ پشتیبانی زیر پیگیری کنید."
)
