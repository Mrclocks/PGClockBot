"""The delivery of one subscription as a single Telegram rich message.

One message replaces the QR photo, its long caption and the separate «آموزش اتصال» bubble: the
title and the admin's success text (which names the order), the QR right under it, one table with
everything about the service and the purchase, then the link with a copy button and the guides
button. Code text in a rich message is not copied on tap on every app, so the link heading points
at the copy button; a link too long for that button is not drawn rich, so the plain message with
tap-to-copy code goes out instead. Rich blocks carry no HTML: the shop's own texts arrive as blocks.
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
)

from app.services.date_display import date_parts
from app.services.formatting import (
    format_bytes,
    format_bytes_left,
    format_expire_short,
    hold_duration_from_info,
    is_on_hold_status,
    parse_expire,
    status_label_plain,
)
from app.services.message_variables import DOMAIN_QR, render_message_template
from app.services.numbers import to_fa_digits
from app.services.rich_markup import html_rich_blocks, right_to_left_lines
from app.services.rich_report import (
    COPY_BUTTON_STYLE,
    TITLE_SIZE,
    RichValue,
    Verbatim,
    edge_aligned_table,
    fits_copy_text,
)
from app.services.rich_text import rich_setting_html
from app.services.users import DEFAULT_SETTINGS

# The guides list opened from a delivery is sent as a new message; editing would replace the card.
GUIDES_FROM_DELIVERY_CALLBACK = "guide:list:0:user:new"
COPY_LINK_LABEL = "📋 کپی لینک اشتراک"
GUIDES_LABEL_DEFAULT = "📘 آموزش اتصال"
SERVICE_NAME_LABEL = "🏷 نام اشتراک"
ORDER_LABEL = "🛒 سفارش"
PRICE_LABEL = "💳 قیمت خرید"
PURCHASE_DATE_LABEL = "📅 تاریخ خرید"
FREE_PRICE = "رایگان"
LINK_HEADING_WITH_COPY = "🔗 لینک اشتراک (برای کپی، دکمهٔ «کپی لینک اشتراک» را بزنید)"
# Separate paragraph blocks are drawn with no space between them, so the heading and the link share
# one paragraph with an empty line between.
LINK_GAP = "\n\n"
UNLIMITED = "نامحدود"
QR_FILENAME = "subscription_qr.png"
ACTIVE_STATUS = "active"
QR_CAPTION_KEY = "qr_caption"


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
    """What the buyer sees once a single subscription is ready.

    ``body`` is plain text, or the blocks of the shop's own formatted text; ``qr_caption`` is the shop's
    own words under the QR.
    """

    title: str
    sub_url: str
    body: str | list[Any] = ""
    qr_caption: list[Any] = field(default_factory=list)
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


def validity_date(info: Mapping[str, Any]) -> str:
    """The expiry date alone; «نامحدود», or the duration that starts on the first connection, when there is none."""
    expires = parse_expire(info.get("expire"))
    return date_parts(expires)["date"] if expires else validity_text(info)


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


def mentions_number(text: str, number: int) -> bool:
    """True when ``text`` holds ``number`` as a whole number, in Latin or Persian digits."""
    forms = {str(int(number)), to_fa_digits(int(number))}
    return any(re.search(rf"(?<!\d){form}(?!\d)", text or "") for form in forms)


def require_copyable_link(sub_url: str) -> None:
    """Refuse the rich layout for a link the copy button cannot hold; the caller sends the plain message.

    Code text in a rich message is not copied on tap on iPhone, so a shown link needs its copy button.
    """
    if not fits_copy_text(sub_url):
        raise ValueError("subscription link does not fit a copy button")


def copy_link_button(sub_url: str) -> RichMessageButton:
    return RichMessageButton(text=COPY_LINK_LABEL, style=COPY_BUTTON_STYLE, copy_text=CopyTextButton(text=sub_url))


def qr_photo_block(qr_png: bytes) -> InputRichBlockPhoto:
    return InputRichBlockPhoto(photo=InputMediaPhoto(media=BufferedInputFile(qr_png, filename=QR_FILENAME)))


def qr_caption_blocks(ui: Mapping[str, str], sub_url: str) -> list[Any]:
    """The shop's «کپشن عکس QR» as blocks for under the QR.

    Empty while the shop keeps the built-in text: the card's own title and copy button already say it.
    """
    raw = ui.get(QR_CAPTION_KEY)
    if not (raw or "").strip() or raw.strip() == DEFAULT_SETTINGS[QR_CAPTION_KEY].strip():
        return []
    template = rich_setting_html(raw)
    return html_rich_blocks(render_message_template(template, domain=DOMAIN_QR, url=sub_url))


def _body_blocks(body: str | list[Any]) -> list[Any]:
    if not isinstance(body, str):
        return body
    text = body.strip()
    return [InputRichBlockParagraph(text=right_to_left_lines(text))] if text else []


def link_paragraph(sub_url: str) -> InputRichBlockParagraph:
    """The link under a bold heading; code text is not copied on tap, so the heading names the button."""
    heading = RichTextBold(text=LINK_HEADING_WITH_COPY)
    return InputRichBlockParagraph(text=[heading, LINK_GAP, RichTextCode(text=sub_url)])


def _action_buttons(card: DeliveryCard) -> list[RichMessageButton]:
    buttons: list[RichMessageButton] = []
    if card.show_link:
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
    """Title and success text, the QR under them, one table with the details, then the link and the actions.

    Raises ``ValueError`` for a shown link too long for its copy button.
    """
    if card.show_link:
        require_copyable_link(card.sub_url)
    blocks: list[Any] = [InputRichBlockSectionHeading(text=card.title, size=TITLE_SIZE)]
    blocks.extend(_body_blocks(card.body))
    blocks.append(qr_photo_block(qr_png))
    blocks.extend(card.qr_caption)
    if card.rows:
        blocks.append(edge_aligned_table(card.rows))
    if card.show_link:
        blocks.append(link_paragraph(card.sub_url))
    buttons = _action_buttons(card)
    if buttons:
        blocks.append(InputRichBlockButtons(buttons=buttons, align="center"))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)
