"""The delivery of one subscription as a single Telegram rich message.

One message replaces the QR photo, its long caption and the separate «آموزش اتصال» bubble: the
title and the admin's success text (which names the order), the QR right under it, one table with
everything about the service and the purchase, then the link with a copy button and the guides
button. Code text in a rich message is not copied on tap, so the link heading points at the copy
button; a link too long for that button is a link, which a long press copies. Rich blocks carry
plain text, so nothing here is HTML-escaped.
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
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockSectionHeading,
    InputRichMessage,
    RichMessageButton,
    RichTextBold,
    RichTextCode,
    RichTextUrl,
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
from app.services.rich_report import TITLE_SIZE, RichValue, Verbatim, edge_aligned_table, fits_copy_text

# The guides list opened from a delivery is sent as a new message; editing would replace the card.
GUIDES_FROM_DELIVERY_CALLBACK = "guide:list:0:user:new"
COPY_LINK_LABEL = "📋 کپی لینک اشتراک"
GUIDES_LABEL_DEFAULT = "📘 آموزش اتصال"
# Starts a line right to left: a line opening with «QR» or a Latin word was laid out left to right.
RTL_MARK = "\u200f"
SERVICE_NAME_LABEL = "🏷 نام اشتراک"
ORDER_LABEL = "🛒 سفارش"
PRICE_LABEL = "💳 قیمت خرید"
PURCHASE_DATE_LABEL = "📅 تاریخ خرید"
FREE_PRICE = "رایگان"
LINK_HEADING = "🔗 لینک اشتراک"
LINK_HEADING_WITH_COPY = "🔗 لینک اشتراک (برای کپی، دکمهٔ «کپی لینک اشتراک» را بزنید)"
# Separate paragraph blocks are drawn with no space between them, so the heading and the link share
# one paragraph with an empty line between.
LINK_GAP = "\n\n"
UNLIMITED = "نامحدود"
LINK_SCHEMES = ("https://", "http://")
QR_FILENAME = "subscription_qr.png"
ACTIVE_STATUS = "active"


@dataclass(frozen=True, slots=True)
class PurchaseRecord:
    """The purchase behind a delivery, as the table shows it; ``price`` is already formatted."""

    service_name: str
    plan_name: str
    order_id: int | None
    price: str | None
    purchased_at: datetime


@dataclass(frozen=True, slots=True)
class DeliveryCard:
    """What the buyer sees once a single subscription is ready."""

    title: str
    sub_url: str
    body: str = ""
    rows: list[tuple[str, RichValue]] = field(default_factory=list)
    show_link: bool = True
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


def delivery_rows(
    record: PurchaseRecord, info: Mapping[str, Any] | None, *, body: str = ""
) -> list[tuple[str, RichValue]]:
    """The one table under the QR: the service first, then the purchase.

    The order number is listed only when the shop's success text above does not name it already.
    """
    rows: list[tuple[str, RichValue]] = []
    if record.service_name.strip():
        rows.append((SERVICE_NAME_LABEL, Verbatim(record.service_name.strip(), ltr=True)))
    rows.extend(service_summary(info, plan_name=record.plan_name))
    if record.order_id is not None and not mentions_number(body, record.order_id):
        rows.append((ORDER_LABEL, str(record.order_id)))
    if record.price:
        rows.append((PRICE_LABEL, record.price))
    rows.append((PURCHASE_DATE_LABEL, date_parts(record.purchased_at)["date"]))
    return rows


def right_to_left_lines(text: str) -> str:
    """Start every line right to left: a line opening with «QR», a link or a Latin word was laid out left to right."""
    return "\n".join(f"{RTL_MARK}{line}" if line.strip() else line for line in text.split("\n"))


def mentions_number(text: str, number: int) -> bool:
    """True when ``text`` holds ``number`` as a whole number, in Latin or Persian digits."""
    forms = {str(int(number)), to_fa_digits(int(number))}
    return any(re.search(rf"(?<!\d){form}(?!\d)", text or "") for form in forms)


def fits_copy_button(sub_url: str) -> bool:
    """Telegram's copy button holds a limited length; a longer link is shown without the button."""
    return fits_copy_text(sub_url)


def copy_link_button(sub_url: str) -> RichMessageButton:
    return RichMessageButton(text=COPY_LINK_LABEL, style="primary", copy_text=CopyTextButton(text=sub_url))


def qr_photo_block(qr_png: bytes) -> InputRichBlockPhoto:
    return InputRichBlockPhoto(photo=InputMediaPhoto(media=BufferedInputFile(qr_png, filename=QR_FILENAME)))


def link_paragraph(sub_url: str, *, with_copy_button: bool) -> InputRichBlockParagraph:
    """The link under a bold heading; code text is not copied on tap, so the heading names the button.

    Without the button a web link is a real link, so a long press still offers to copy it.
    """
    heading = LINK_HEADING_WITH_COPY if with_copy_button else LINK_HEADING
    return InputRichBlockParagraph(text=[RichTextBold(text=heading), LINK_GAP, _link_text(sub_url, with_copy_button)])


def _link_text(sub_url: str, with_copy_button: bool) -> RichTextCode | RichTextUrl:
    if not with_copy_button and sub_url.lower().startswith(LINK_SCHEMES):
        return RichTextUrl(text=sub_url, url=sub_url)
    return RichTextCode(text=sub_url)


def _has_copy_button(card: DeliveryCard) -> bool:
    return card.show_link and fits_copy_button(card.sub_url)


def _action_buttons(card: DeliveryCard) -> list[RichMessageButton]:
    buttons: list[RichMessageButton] = []
    if _has_copy_button(card):
        buttons.append(copy_link_button(card.sub_url))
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
    """Title and success text, the QR under them, one table with the details, then the link and the actions."""
    blocks: list[Any] = [InputRichBlockSectionHeading(text=card.title, size=TITLE_SIZE)]
    if card.body.strip():
        blocks.append(InputRichBlockParagraph(text=right_to_left_lines(card.body.strip())))
    blocks.append(qr_photo_block(qr_png))
    if card.rows:
        blocks.append(edge_aligned_table(card.rows))
    if card.show_link:
        blocks.append(link_paragraph(card.sub_url, with_copy_button=_has_copy_button(card)))
    buttons = _action_buttons(card)
    if buttons:
        blocks.append(InputRichBlockButtons(buttons=buttons, align="center"))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)
