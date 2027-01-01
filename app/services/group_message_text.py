"""The text of a group message, campaign or direct message: checked before it is stored, shown as it will be read.

Staff write Telegram HTML. A shop may hide a link behind words only with the same permission that lets it put
link buttons under a message, since a hidden address is what a customer cannot check. Rows stored before shops
could use tags keep ``is_html`` off and are sent exactly as typed.
"""

from __future__ import annotations

import html
import re

from sqlalchemy import Row

from app.db.models import BroadcastLog, TargetedCampaign
from app.services.message_html import html_visible_text
from app.services.telegram_html import normalize_telegram_html

_LINK_TAG_RE = re.compile(r"<a\s", re.IGNORECASE)
# A stored message, or the columns the send worker reads of a broadcast.
MessageRow = BroadcastLog | TargetedCampaign | Row
LINKS_NOT_ALLOWED = "متن لینک‌دار برای فروشگاه شما باز نیست. خود آدرس را بنویسید یا از مالک دسترسی لینک بگیرید."


def checked_message_html(raw: object, *, allow_links: bool) -> str:
    """Staff text as the HTML Telegram accepts; ``ValueError`` for broken tags or a link that is not allowed."""
    body = normalize_telegram_html(str(raw or "").replace("\x00", "").strip())
    if not allow_links and _LINK_TAG_RE.search(body):
        raise ValueError(LINKS_NOT_ALLOWED)
    return body


def _is_html(row: MessageRow) -> bool:
    """A platform broadcast was always HTML; every other row says so itself."""
    return bool(row.is_html) or (not isinstance(row, TargetedCampaign) and row.shop_id is None)


def outgoing_html(row: MessageRow) -> str:
    """The stored text as the HTML to send."""
    return row.text if _is_html(row) else html.escape(row.text, quote=False)


def readable_text(row: MessageRow) -> str:
    """The stored text as the customer reads it, without tags."""
    return html_visible_text(row.text) if _is_html(row) else row.text
