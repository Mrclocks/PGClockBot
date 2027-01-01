"""Fill the variables of staff messages and general texts for the person who reads them.

A group message can name its reader and their service. The values come from the rows already saved here (one
query per batch), never from the panel, so a message to thousands of people costs the panel nothing. The
service is the reader's own in the shop that sends: the one that ends first, or the last one that ended.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.formatting import UNLIMITED_TRAFFIC_LABEL, format_bytes_left
from app.services.message_html import fit_html
from app.services.message_variables import (
    DOMAIN_GENERAL,
    DOMAIN_STAFF_MESSAGE,
    render_message_template,
    sample_values,
    staff_message_keys,
)
from app.services.numbers import to_fa_digits
from app.services.rich_text import outbound_setting_text, rich_setting_html, visible_text
from app.services.service_scope import shop_services_clause
from app.services.users import get_all_settings

SECONDS_PER_DAY = 86400
# A name longer than this would push the message itself out of Telegram's limit.
VALUE_MAX = 64
UNNAMED = "دوست عزیز"
UNKNOWN = "—"
NO_SERVICE = {"service_name": "سرویس شما", "days_left": UNKNOWN, "traffic_left": UNKNOWN}


def reader_name(user: object | None) -> str:
    """What a text calls its reader."""
    name = str(getattr(user, "full_name", None) or "").strip()
    return name[:VALUE_MAX] or UNNAMED


def _named(body: str, keys: Collection[str]) -> set[str]:
    return {key for key in keys if f"{{{key}}}" in body}


def _days_left(expires: datetime | None, *, synced: bool, now: datetime) -> str:
    if expires is None:
        return UNLIMITED_TRAFFIC_LABEL if synced else UNKNOWN
    return to_fa_digits(max(0, math.ceil((expires - now).total_seconds() / SECONDS_PER_DAY)))


def _traffic_left(used: int | None, measured: int | None, limit: int | None, *, synced: bool) -> str:
    cap = measured if measured is not None else limit
    if synced and not cap:
        return UNLIMITED_TRAFFIC_LABEL
    if used is None or cap is None:
        return UNKNOWN
    return to_fa_digits(format_bytes_left(used, cap))


async def _service_values(
    session: AsyncSession, user_ids: Collection[int], *, shop_id: int | None
) -> dict[int, dict[str, str]]:
    """Each person's service in the sending shop that ends first; one that already ended only when it is all they have."""
    now = datetime.now(timezone.utc)
    has_ended = UserService.quota_expire_at.is_not(None) & (UserService.quota_expire_at < now)
    rows = await session.execute(
        select(
            UserService.bot_user_id, UserService.display_name, UserService.pg_username, UserService.quota_expire_at,
            UserService.quota_synced_at, UserService.quota_data_limit_bytes, UserService.activity_used_bytes,
            UserService.activity_limit_bytes,
        )
        .where(
            UserService.bot_user_id.in_(user_ids), shop_services_clause(shop_id), UserService.is_cancelled.is_(False)
        )
        .distinct(UserService.bot_user_id)
        .order_by(
            UserService.bot_user_id, has_ended,
            case((has_ended, None), else_=UserService.quota_expire_at).asc().nulls_last(),
            UserService.quota_expire_at.desc().nulls_last(), UserService.id.desc(),
        )
    )
    values = {}
    for row in rows:
        synced = row.quota_synced_at is not None
        values[int(row.bot_user_id)] = {
            "service_name": str(row.display_name or row.pg_username or "")[:VALUE_MAX] or NO_SERVICE["service_name"],
            "days_left": _days_left(row.quota_expire_at, synced=synced, now=now),
            "traffic_left": _traffic_left(
                row.activity_used_bytes, row.activity_limit_bytes, row.quota_data_limit_bytes, synced=synced
            ),
        }
    return values


async def personal_bodies(
    session: AsyncSession, body: str, user_ids: Collection[int], *, shop_id: int | None, limit: int
) -> dict[int, str]:
    """``body`` (Telegram HTML) as each of these people gets it; the text itself when it names no variable.

    ``limit`` is how many characters Telegram shows: a text that grows past it is cut, never refused.
    """
    named = _named(body, staff_message_keys())
    if not named or not user_ids:
        return dict.fromkeys((int(user_id) for user_id in user_ids), body)
    names: dict[int, str | None] = {}
    if "user_name" in named:
        rows = await session.execute(select(BotUser.id, BotUser.full_name).where(BotUser.id.in_(user_ids)))
        names = {int(row.id): row.full_name for row in rows}
    shop: dict[str, str] = {}
    if "shop_title" in named:
        ui = await get_all_settings(session, reseller_id=int(shop_id) if shop_id else 0)
        shop = {"shop_title": visible_text(ui.get("shop_title"))}
    services = await _service_values(session, user_ids, shop_id=shop_id) if named & NO_SERVICE.keys() else {}
    out = {}
    for user_id in map(int, user_ids):
        name = str(names.get(user_id) or "").strip()[:VALUE_MAX] or UNNAMED
        values = {**shop, "user_name": name, **services.get(user_id, NO_SERVICE)}
        out[user_id] = fit_html(render_message_template(body, domain=DOMAIN_STAFF_MESSAGE, **values), limit)
    return out


def sample_body(body: str) -> str:
    """``body`` with the sample values of «متغیرهای پیام», for a preview or a test send."""
    return render_message_template(body, domain=DOMAIN_STAFF_MESSAGE, **sample_values(staff_message_keys()))


def _general_values(ui: Mapping[str, Any], user: object | None) -> dict[str, str]:
    return {"shop_title": visible_text(ui.get("shop_title")), "user_name": reader_name(user)}


def general_text(
    ui: Mapping[str, Any], raw: str | None, user: object | None, **options: Any
) -> tuple[str, dict[str, Any]]:
    """A general text (support, guide, empty lists, …) for its reader; ``options`` as in ``outbound_setting_text``."""
    return outbound_setting_text(raw, domain=DOMAIN_GENERAL, **_general_values(ui, user), **options)


def general_plain_text(ui: Mapping[str, Any], raw: str | None, user: object | None) -> str:
    """The same text without formatting, for an alert or the Mini App."""
    filled = render_message_template(rich_setting_html(raw), domain=DOMAIN_GENERAL, **_general_values(ui, user))
    return visible_text(filled)
