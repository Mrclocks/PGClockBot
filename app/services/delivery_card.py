"""The delivery of one subscription as a single Telegram rich message.

One message replaces the QR photo, its long caption and the separate «آموزش اتصال» bubble: the
title and the admin's success text, a short summary table, the link with a copy button and the
guides button, then one folded section with the QR for a second device and the record details
(username, order, total volume, expiry). Code text in a rich message is not copied on tap, so the
link heading points at the copy button instead. Rich blocks carry plain text, so nothing here is
HTML-escaped.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from aiogram.types import (
    BufferedInputFile,
    CopyTextButton,
    InputMediaPhoto,
    InputRichBlockButtons,
    InputRichBlockDetails,
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockSectionHeading,
    InputRichMessage,
    RichBlockCaption,
    RichMessageButton,
    RichTextBold,
    RichTextCode,
)

from app.services.date_display import date_parts
from app.services.formatting import (
    format_bytes,
    format_bytes_left,
    format_expire_short,
    hold_duration_from_info,
    is_on_hold_status,
    status_label_plain,
)
from app.services.numbers import to_fa_digits
from app.services.rich_report import TITLE_SIZE, RichValue, Verbatim, edge_aligned_table

# The guides list opened from a delivery is sent as a new message; editing would replace the card.
GUIDES_FROM_DELIVERY_CALLBACK = "guide:list:0:user:new"
COPY_LINK_LABEL = "📋 کپی لینک اشتراک"
GUIDES_LABEL_DEFAULT = "📘 آموزش اتصال"
QR_CAPTION_DEFAULT = "برای اتصال دستگاه دیگر، این QR را اسکن کنید."
# Starts with a Persian word (and a right-to-left mark): a leading «QR» made Telegram lay the line out left to right.
RTL_MARK = "\u200f"
DETAILS_SUMMARY = f"{RTL_MARK}📲 کد QR و جزئیات بیشتر"
USERNAME_LABEL = "👤 نام کاربری"
ORDER_LABEL = "🛒 سفارش"
PRICE_LABEL = "💳 قیمت خرید"
PURCHASE_DATE_LABEL = "📅 تاریخ خرید"
FREE_PRICE = "رایگان"
LINK_HEADING = "🔗 لینک اشتراک"
LINK_HEADING_WITH_COPY = "🔗 لینک اشتراک (برای کپی، دکمهٔ «کپی لینک اشتراک» را بزنید)"
UNLIMITED = "نامحدود"
# Telegram's CopyTextButton takes 1-256 characters.
COPY_TEXT_LIMIT = 256
QR_FILENAME = "subscription_qr.png"
ACTIVE_STATUS = "active"


@dataclass(frozen=True, slots=True)
class DeliveryCard:
    """What the buyer sees once a single subscription is ready."""

    title: str
    sub_url: str
    body: str = ""
    summary: list[tuple[str, RichValue]] = field(default_factory=list)
    details: list[tuple[str, RichValue]] = field(default_factory=list)
    show_link: bool = True
    qr_caption: str = QR_CAPTION_DEFAULT
    guides_label: str | None = None
    guides_style: str | None = None


def volume_text(info: Mapping[str, Any]) -> str:
    """The service's total volume, «۱۰ گیگ», or «نامحدود» without a cap."""
    limit = info.get("data_limit")
    return format_bytes(limit) if limit else UNLIMITED


def volume_left_text(info: Mapping[str, Any]) -> str | None:
    """What is still left once some traffic was used; None for a fresh or unlimited service."""
    limit = info.get("data_limit")
    used = info.get("used_traffic") or 0
    if not limit or used <= 0:
        return None
    return format_bytes_left(used, limit)


def validity_text(info: Mapping[str, Any]) -> str:
    """Expiry date and whole days left, or the duration that starts on the first connection."""
    status = info.get("status")
    shown = format_expire_short(
        info.get("expire"), status=status, expire_duration=hold_duration_from_info(info)
    )
    if shown == "—" and not is_on_hold_status(status):
        return UNLIMITED
    return shown


def service_summary(info: Mapping[str, Any] | None, *, plan_name: str) -> list[tuple[str, RichValue]]:
    """Plan, volume and validity; the status only when it is not the expected «فعال»."""
    rows: list[tuple[str, RichValue]] = []
    if plan_name.strip():
        rows.append(("💎 پلن", Verbatim(plan_name.strip())))
    if not info:
        return rows
    rows.append(("📦 حجم", volume_text(info)))
    left = volume_left_text(info)
    if left:
        rows.append(("🔋 حجم باقی‌مانده", left))
    rows.append(("⏱ اعتبار", validity_text(info)))
    status = str(info.get("status") or "").strip().lower()
    if status and status != ACTIVE_STATUS and not is_on_hold_status(status):
        rows.append(("📶 وضعیت", status_label_plain(status)))
    return rows


def record_details(
    username: str, *, order_id: int | None, body: str = "", amount: str | None = None, purchased_at: datetime
) -> list[tuple[str, RichValue]]:
    """The folded record: what the summary and the success text do not show already.

    The summary carries the plan, volume and expiry; the shop's success text usually names the
    order, so the order number is listed only when that text does not mention it.
    """
    rows: list[tuple[str, RichValue]] = []
    if username.strip():
        rows.append((USERNAME_LABEL, Verbatim(username.strip(), ltr=True)))
    if order_id is not None and not mentions_number(body, order_id):
        rows.append((ORDER_LABEL, str(order_id)))
    if amount:
        rows.append((PRICE_LABEL, amount))
    rows.append((PURCHASE_DATE_LABEL, date_parts(purchased_at)["date"]))
    return rows


def right_to_left_lines(text: str) -> str:
    """Start every line right to left: a line opening with «QR», a link or a Latin word was laid out left to right."""
    return "\n".join(f"{RTL_MARK}{line}" if line.strip() else line for line in text.split("\n"))


def mentions_number(text: str, number: int) -> bool:
    """True when ``text`` holds ``number`` as a whole number, in Latin or Persian digits."""
    forms = {str(int(number)), to_fa_digits(int(number))}
    return any(re.search(rf"(?<!\d){form}(?!\d)", text or "") for form in forms)


def _has_copy_button(card: DeliveryCard) -> bool:
    return card.show_link and 0 < len(card.sub_url) <= COPY_TEXT_LIMIT


def _action_buttons(card: DeliveryCard) -> list[RichMessageButton]:
    buttons: list[RichMessageButton] = []
    if _has_copy_button(card):
        buttons.append(
            RichMessageButton(text=COPY_LINK_LABEL, style="primary", copy_text=CopyTextButton(text=card.sub_url))
        )
    if card.guides_label:
        buttons.append(
            RichMessageButton(
                text=card.guides_label[:64],
                style=card.guides_style,
                callback_data=GUIDES_FROM_DELIVERY_CALLBACK,
            )
        )
    return buttons


def build_delivery_rich(card: DeliveryCard, qr_png: bytes) -> InputRichMessage:
    """Summary first, then the link and actions, then the QR and the record details folded together."""
    blocks: list[Any] = [InputRichBlockSectionHeading(text=card.title, size=TITLE_SIZE)]
    if card.body.strip():
        blocks.append(InputRichBlockParagraph(text=right_to_left_lines(card.body.strip())))
    if card.summary:
        blocks.append(edge_aligned_table(card.summary))
    if card.show_link:
        heading = LINK_HEADING_WITH_COPY if _has_copy_button(card) else LINK_HEADING
        blocks.append(InputRichBlockParagraph(text=RichTextBold(text=heading)))
        blocks.append(InputRichBlockParagraph(text=RichTextCode(text=card.sub_url)))
    buttons = _action_buttons(card)
    if buttons:
        blocks.append(InputRichBlockButtons(buttons=buttons, align="center"))
    folded: list[Any] = [
        InputRichBlockPhoto(
            photo=InputMediaPhoto(media=BufferedInputFile(qr_png, filename=QR_FILENAME)),
            caption=RichBlockCaption(text=right_to_left_lines(card.qr_caption.strip() or QR_CAPTION_DEFAULT)),
        )
    ]
    if card.details:
        folded.append(edge_aligned_table(card.details))
    blocks.append(InputRichBlockDetails(summary=DETAILS_SUMMARY, blocks=folded))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)
