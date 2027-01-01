"""Send a settings text to the sender's own Telegram account, as customers will read it, before it is saved.

Nothing is stored. The variables hold the samples of «متغیرهای پیام», so the message names no real customer.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.broadcast_test_send import send_test_text
from app.services.message_html import html_visible_text
from app.services.message_variables import SETTING_DOMAIN, render_message_template, sample_values, vars_for_domain
from app.services.rich_text import HTML_TEXT_KEYS, check_html_text, rich_setting_html

TELEGRAM_TEXT_MAX = 4096
EMPTY = "متنی برای ارسال نیست"
NOT_A_MESSAGE = "این متن پیام جداگانه نیست"
TOO_LONG = "متن از حد یک پیام تلگرام بلندتر است"


def sample_setting_html(key: str, raw: str) -> str:
    """The text of setting ``key`` as Telegram HTML with sample values; ``ValueError`` says what to correct."""
    if key not in HTML_TEXT_KEYS:
        raise ValueError(NOT_A_MESSAGE)
    check_html_text(raw)
    body = rich_setting_html(raw)
    domain = SETTING_DOMAIN.get(key)
    if domain:
        samples = sample_values(var.key for var in vars_for_domain(domain))
        body = render_message_template(body, domain=domain, **samples)
    words = html_visible_text(body).strip()
    if not words:
        raise ValueError(EMPTY)
    if len(words) > TELEGRAM_TEXT_MAX:
        raise ValueError(TOO_LONG)
    return body


async def send_test_setting(session: AsyncSession, *, shop_id: int | None, key: str, text: str) -> int:
    """Send it through the bot of ``shop_id`` (the platform's for None); how many accounts got it."""
    return await send_test_text(session, shop_id=shop_id, body=sample_setting_html(key, text))
