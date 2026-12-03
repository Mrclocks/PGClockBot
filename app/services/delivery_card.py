"""The delivery of one subscription as a single Telegram rich message.

One message replaces the QR photo, its long caption and the separate «آموزش اتصال» bubble: the
title and the admin's success text, a short summary table, the link as tap-to-copy code with a
copy button and the guides button, the QR for a second device, and the record details
(username, order) folded away. Rich blocks carry plain text, so nothing here is HTML-escaped.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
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

from app.services.formatting import (
    format_bytes,
    format_bytes_ratio,
    format_expire_short,
    hold_duration_from_info,
    is_on_hold_status,
    status_label_plain,
)
from app.services.rich_report import TITLE_SIZE, RichValue, Verbatim, key_value_table

# The guides list opened from a delivery is sent as a new message; editing would replace the card.
GUIDES_FROM_DELIVERY_CALLBACK = "guide:list:0:user:new"
COPY_LINK_LABEL = "📋 کپی لینک اشتراک"
GUIDES_LABEL_DEFAULT = "📘 آموزش اتصال"
QR_CAPTION_DEFAULT = "برای اتصال دستگاه دیگر، این QR را اسکن کنید."
DETAILS_SUMMARY = "🧾 جزئیات سفارش"
LINK_HEADING = "🔗 لینک اشتراک (لمس کنید تا کپی شود)"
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
    """«۱۰ گیگ» for a fresh service; «used از limit» once traffic was used; «نامحدود» without a cap."""
    limit = info.get("data_limit")
    if not limit:
        return UNLIMITED
    used = info.get("used_traffic") or 0
    if used > 0:
        return format_bytes_ratio(used, limit, joiner=" از ")
    return format_bytes(limit)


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
    rows.append(("⏱ اعتبار", validity_text(info)))
    status = str(info.get("status") or "").strip().lower()
    if status and status != ACTIVE_STATUS and not is_on_hold_status(status):
        rows.append(("📶 وضعیت", status_label_plain(status)))
    return rows


def _action_buttons(card: DeliveryCard) -> list[RichMessageButton]:
    buttons: list[RichMessageButton] = []
    if card.show_link and 0 < len(card.sub_url) <= COPY_TEXT_LIMIT:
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
    """Summary first, then the link and actions, then the QR, then the folded record details."""
    blocks: list[Any] = [InputRichBlockSectionHeading(text=card.title, size=TITLE_SIZE)]
    if card.body.strip():
        blocks.append(InputRichBlockParagraph(text=card.body.strip()))
    if card.summary:
        blocks.append(key_value_table(card.summary))
    if card.show_link:
        blocks.append(InputRichBlockParagraph(text=RichTextBold(text=LINK_HEADING)))
        blocks.append(InputRichBlockParagraph(text=RichTextCode(text=card.sub_url)))
    buttons = _action_buttons(card)
    if buttons:
        blocks.append(InputRichBlockButtons(buttons=buttons, align="center"))
    blocks.append(
        InputRichBlockPhoto(
            photo=InputMediaPhoto(media=BufferedInputFile(qr_png, filename=QR_FILENAME)),
            caption=RichBlockCaption(text=card.qr_caption.strip() or QR_CAPTION_DEFAULT),
        )
    )
    if card.details:
        blocks.append(InputRichBlockDetails(summary=DETAILS_SUMMARY, blocks=[key_value_table(card.details)]))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)
