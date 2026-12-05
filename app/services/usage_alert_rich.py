"""The low-time and low-volume alerts as Telegram rich messages, and how they are sent.

A rich alert leads with what is *left*: a heading for the alert, the shop's own alert text when it
wrote one (premium emoji kept), a table with the service, the volume and time left, the expiry
date and the renewal price and wallet, then the next step. When Telegram refuses the rich message
the HTML alert of ``usage_alert_messages`` is sent instead, so a shop still alerts its customers.
Rich blocks carry plain text, so values are never escaped here and can never become markup.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InputRichBlockFooter,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichMessage,
    Message,
)

from app.db.models import UserService
from app.services.date_display import date_parts
from app.services.formatting import UNLIMITED_TRAFFIC_LABEL, format_bytes_left, format_bytes_ratio
from app.services.message_variables import DOMAIN_USAGE_ALERT, render_message_template
from app.services.numbers import to_fa_digits
from app.services.rich_report import TITLE_SIZE, RichValue, Verbatim, key_value_table
from app.services.rich_text import html_rich_pieces, rich_plain_text, rich_setting_html
from app.services.service_period import period_usage
from app.services.usage_alert_messages import (
    TIME_TEXT_KEY,
    TRAFFIC_TEXT_KEY,
    days_left,
    renewal_hint,
    send_alert_with_default_fallback,
    time_alert_text,
    traffic_alert_text,
)
from app.services.usage_alerts import ALERT_TIME, AlertExtras, time_alert_markup, traffic_alert_markup
from app.services.users import on

logger = logging.getLogger(__name__)

TIME_TITLE = "⏰ زمان سرویس رو به پایان است"
TRAFFIC_TITLE = "📉 حجم سرویس رو به پایان است"
SERVICE_LABEL = "👤 سرویس"
TRAFFIC_LEFT_LABEL = "🔋 حجم باقی‌مانده"
TIME_LEFT_LABEL = "⏳ زمان باقی‌مانده"
EXPIRY_LABEL = "📅 تاریخ انقضا"
UNLIMITED_TIME = "نامحدود"
EXPIRED = "به پایان رسیده"
UNDER_AN_HOUR = "کمتر از یک ساعت"
SECONDS_PER_DAY = 86400
SECONDS_PER_HOUR = 3600


@dataclass(frozen=True, slots=True)
class UsageFacts:
    """What the alert job read from the panel for one service, in this period's terms.

    ``traffic`` is ``(used, limit)`` in bytes, or None when the service has no volume limit.
    """

    service_id: int
    service_name: str
    expire: datetime | None
    traffic: tuple[float, float] | None


def period_traffic(service: UserService, info: dict[str, Any]) -> tuple[float, float] | None:
    """This period's ``(used, limit)``: a renewal adds fresh volume on top of lifetime usage."""
    try:
        limit = float(info.get("data_limit") or 0)
        used = float(info.get("used_traffic") or 0)
    except (TypeError, ValueError):
        return None
    if limit <= 0:
        return None
    return period_usage(service, used, limit, info.get("lifetime_used_traffic"))


def time_left_text(expire: datetime | None, now: datetime) -> str:
    """«3 روز و 5 ساعت», «5 ساعت» or «کمتر از یک ساعت»; «نامحدود» without an expiry."""
    if expire is None:
        return UNLIMITED_TIME
    seconds = int((expire - now).total_seconds())
    if seconds <= 0:
        return EXPIRED
    days, rest = divmod(seconds, SECONDS_PER_DAY)
    hours = rest // SECONDS_PER_HOUR
    if days and hours:
        return f"{days} روز و {hours} ساعت"
    if days:
        return f"{days} روز"
    return f"{hours} ساعت" if hours else UNDER_AN_HOUR


def traffic_left_text(traffic: tuple[float, float] | None) -> str:
    """The volume still left, «10 گیگ»; «نامحدود» without a limit."""
    if traffic is None:
        return UNLIMITED_TRAFFIC_LABEL
    used, limit = traffic
    return format_bytes_left(used, limit)


def usage_alert_rich(
    ui: dict, kind: str, facts: UsageFacts, *, now: datetime, extras: AlertExtras, renew_button: bool
) -> InputRichMessage:
    """Heading, the shop's text, the table of what is left and the renewal, the warning, then the next step."""
    title = TIME_TITLE if kind == ALERT_TIME else TRAFFIC_TITLE
    blocks: list[Any] = [InputRichBlockSectionHeading(text=title, size=TITLE_SIZE)]
    shop_text = _shop_text_pieces(ui, kind, facts, now)
    if shop_text:
        blocks.append(InputRichBlockParagraph(text=shop_text))
    renewal = extras.renewal_view(facts.service_id)
    blocks.append(key_value_table(_facts_rows(kind, facts, now) + list(renewal.rows)))
    if renewal.warning:
        blocks.append(InputRichBlockParagraph(text=renewal.warning))
    renewable = facts.service_id not in extras.not_renewable
    blocks.append(InputRichBlockFooter(text=renewal_hint(renew_button=renew_button, renewable=renewable)))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)


def _facts_rows(kind: str, facts: UsageFacts, now: datetime) -> list[tuple[str, RichValue]]:
    """The alert's own subject first, then the other one, so the reason is the first thing read."""
    traffic_row: tuple[str, RichValue] = (TRAFFIC_LEFT_LABEL, traffic_left_text(facts.traffic))
    time_row: tuple[str, RichValue] = (TIME_LEFT_LABEL, time_left_text(facts.expire, now))
    ordered = [time_row, traffic_row] if kind == ALERT_TIME else [traffic_row, time_row]
    rows: list[tuple[str, RichValue]] = [(SERVICE_LABEL, Verbatim(facts.service_name, ltr=True)), *ordered]
    if facts.expire is not None:
        rows.append((EXPIRY_LABEL, date_parts(facts.expire)["date"]))
    return rows


def _shop_text_pieces(ui: dict, kind: str, facts: UsageFacts, now: datetime) -> list[Any]:
    """The shop's own alert text with plain values filled in; empty when it kept the built-in text."""
    key = TIME_TEXT_KEY if kind == ALERT_TIME else TRAFFIC_TEXT_KEY
    template = rich_setting_html(ui.get(key)).strip()
    if not template:
        return []
    values = _template_values(ui, facts, now)
    return [
        render_message_template(piece, domain=DOMAIN_USAGE_ALERT, html=False, **values)
        if isinstance(piece, str)
        else piece
        for piece in html_rich_pieces(template)
    ]


def _template_values(ui: dict, facts: UsageFacts, now: datetime) -> dict[str, str]:
    """The same placeholder values the HTML alert fills in."""
    left = days_left(facts.expire, now) if facts.expire is not None else None
    return {
        "service_name": facts.service_name,
        "days_left": to_fa_digits(max(0, math.ceil(left or 0))),
        "expire_date": to_fa_digits(date_parts(facts.expire)["date"]) if facts.expire is not None else "",
        "traffic_left": to_fa_digits(traffic_left_text(facts.traffic)),
        "traffic_used": format_bytes_ratio(*facts.traffic, joiner=" از ") if facts.traffic else "",
        "shop_title": rich_plain_text(ui.get("shop_title")),
    }


def _html_alert(ui: dict, kind: str, facts: UsageFacts, *, now: datetime, renew_button: bool, renewable: bool) -> str:
    if kind == ALERT_TIME and facts.expire is not None:
        return time_alert_text(
            ui, service_name=facts.service_name, expire=facts.expire, now=now,
            renew_button=renew_button, renewable=renewable,
        )
    used, limit = facts.traffic or (0.0, 0.0)
    return traffic_alert_text(ui, service_name=facts.service_name, used=used, limit=limit)


async def send_usage_alert(
    bot: Bot, chat_id: int, ui: dict, kind: str, facts: UsageFacts, *, now: datetime, extras: AlertExtras
) -> Message:
    """Send the rich alert; when Telegram refuses it, the HTML alert with the same buttons.

    Any other error is raised: the alert may have reached the chat, so the caller decides, as it
    does for the HTML alert.
    """
    renew_button = on(ui.get("one_tap_renew_enabled", "1"))
    renewable = facts.service_id not in extras.not_renewable
    if kind == ALERT_TIME:
        markup = time_alert_markup(ui, facts.service_id, extras)
    else:
        markup = traffic_alert_markup(ui, facts.service_id, extras)
    rich = usage_alert_rich(ui, kind, facts, now=now, extras=extras, renew_button=renew_button)
    try:
        return await bot.send_rich_message(chat_id=chat_id, rich_message=rich, reply_markup=markup)
    except TelegramBadRequest:
        logger.warning("rich usage alert refused chat_id=%s; sending the text alert", chat_id, exc_info=True)
    return await send_alert_with_default_fallback(
        bot,
        chat_id,
        ui,
        lambda shop_ui: _html_alert(shop_ui, kind, facts, now=now, renew_button=renew_button, renewable=renewable),
        note=extras.note_for(facts.service_id),
        markup=markup,
    )
