"""The «لینک و QR» screen of one service as a single rich message: the title, the QR and the link.

It is a throwaway screen: its only button goes back to the service card, which replaces it.
Rich blocks carry no HTML; the shop's own QR caption arrives as blocks.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramServerError
from aiogram.types import InlineKeyboardMarkup, InputRichBlockButtons, InputRichBlockSectionHeading, InputRichMessage
from pydantic import ValidationError
from qrcode.exceptions import DataOverflowError

from app.services.delivery import RichDeliveryOutcome
from app.services.delivery_card import (
    copy_link_button,
    link_paragraph,
    qr_caption_blocks,
    qr_photo_block,
    require_copyable_link,
)
from app.services.qrcode_gen import make_shop_qr
from app.services.rich_report import TITLE_SIZE
from app.services.users import on

logger = logging.getLogger(__name__)

LINK_CARD_TITLE = "🔗 لینک و QR اشتراک"


def build_link_card_rich(
    sub_url: str, qr_png: bytes | None, *, show_link: bool, qr_caption: Sequence[Any] = ()
) -> InputRichMessage:
    """Title, then the QR and the shop's words under it when there is one, then the link and its copy button when the shop shows the link.

    Raises ``ValueError`` when there is nothing to show or the shown link is too long for its copy button.
    """
    if not sub_url:
        raise ValueError("subscription link is empty")
    if qr_png is None and not show_link:
        raise ValueError("nothing to show without the QR and the link")
    if show_link:
        require_copyable_link(sub_url)
    blocks: list[Any] = [InputRichBlockSectionHeading(text=LINK_CARD_TITLE, size=TITLE_SIZE)]
    if qr_png is not None:
        blocks.append(qr_photo_block(qr_png))
        blocks.extend(qr_caption)
    if show_link:
        blocks.append(link_paragraph(sub_url))
        blocks.append(InputRichBlockButtons(buttons=[copy_link_button(sub_url)], align="center"))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)


async def send_link_card(
    bot: Bot,
    chat_id: int,
    sub_url: str,
    ui: dict[str, str],
    *,
    reply_markup: InlineKeyboardMarkup,
) -> RichDeliveryOutcome:
    """Send the card; only a refusal lets the caller fall back, since a timeout may have delivered it."""
    try:
        qr = await asyncio.to_thread(make_shop_qr, sub_url, ui) if on(ui.get("qr_enabled", "1")) else None
        rich = build_link_card_rich(
            sub_url,
            qr.getvalue() if qr else None,
            show_link=on(ui.get("show_sub_link_in_text", "1")),
            qr_caption=qr_caption_blocks(ui, sub_url),
        )
    except (DataOverflowError, OSError, ValueError, ValidationError):
        logger.warning("link card not built; showing the photo or text", exc_info=True)
        return RichDeliveryOutcome.REFUSED
    try:
        await bot.send_rich_message(chat_id=chat_id, rich_message=rich, reply_markup=reply_markup)
    except (TelegramNetworkError, TelegramServerError):
        logger.warning("link card outcome unknown chat_id=%s; not sent again", chat_id, exc_info=True)
        return RichDeliveryOutcome.UNKNOWN
    except TelegramAPIError:
        logger.warning("link card refused chat_id=%s; showing the photo or text", chat_id, exc_info=True)
        return RichDeliveryOutcome.REFUSED
    return RichDeliveryOutcome.SENT
