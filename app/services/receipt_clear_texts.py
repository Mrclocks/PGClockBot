"""The customer notice of a receipt rejected by a bulk queue clear (``receipt_queue_clear``); kept apart so the
notice sender can import it without the order services."""

from __future__ import annotations

REJECTED_ACTION = "receipt_cleared"
REJECTED_TEXT = (
    "❌ <b>رسید پرداخت شما رد شد</b>\n"
    "رسید پرداخت <code>{name}</code> بررسی و رد شد. "
    "اگر مبلغ را واریز کرده‌اید، از دکمهٔ پشتیبانی زیر پیگیری کنید."
)
