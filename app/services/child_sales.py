"""Whether a representative sells sub-representation in its own bot, and its settings for it.

Three things must be on: the platform owner's switch, the representative's own, and its package's right to have
sub-representatives. The two switches start on, so the package decides.
"""

from __future__ import annotations

import html
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, ResellerProfile
from app.services.child_offers import misfits, place_refusal
from app.services.child_packages import own_profile, packages_of
from app.services.child_sales_fields import AUTO_KEY, CHILD_SALES_DEFAULTS, SALES_FIELDS, SELL_KEY
from app.services.org_principals import DEPTH_ONE, STATUS_ACTIVE
from app.services.representative_parent_state import subscription_stopped
from app.services.representative_plan_fields import CHILD_SALES_KEY, REPRESENTATIVE_PLAN_DEFAULTS
from app.services.representative_rights import creation_refusal, may_create_children
from app.services.rich_text import unpack_rich_text
from app.services.terms import GATE_META
from app.services.users import get_setting, get_setting_values, set_settings_bulk

_ON = frozenset({"1", "true", "yes", "on"})
TERMS_ON, TERMS_TEXT = GATE_META["buy_reseller"]["enabled"], GATE_META["buy_reseller"]["text"]
TERMS_MAX = 3000
TERMS_TOO_LONG = "متن قوانین حداکثر ۳۰۰۰ حرف است"
NOT_ALLOWED_YET = "فروش زیرمجموعگی را مدیر اصلی بسته است"
IS_TURNED_OFF = "فروش در ربات خاموش است و مشتری دکمهٔ خرید را نمی‌بیند"
SUBSCRIPTION_STOPPED = "اشتراک شما فعال نیست؛ با تمدید آن، فروش هم باز می‌شود"
NO_PACKAGE_ON = "هیچ پلن زیرمجموعه‌ای روشن نیست؛ دست‌کم یکی را روشن کنید"
NOTHING_FITS = "هیچ پلن روشنی در حجم، کاربر یا اعتبار آزاد شما جا نمی‌شود"
VALUE_INVALID = "مقدار این تنظیم درست نیست؛ صفحه را تازه کنید"


@dataclass(frozen=True, slots=True)
class SalesState:
    """A representative's settings, and why its customers are not offered its packages right now."""

    values: dict[str, str]
    is_allowed: bool
    # Empty while customers are offered something.
    gap: str
    # What a customer agrees to before asking; empty is no question at all.
    terms: str = ""

    @property
    def is_on(self) -> bool:
        return self.values[SELL_KEY] in _ON

    @property
    def is_open(self) -> bool:
        return not self.gap

    @property
    def can_turn_on(self) -> bool:
        """Its own switch is all that keeps customers from seeing the packages, as far as switches go."""
        return self.is_allowed and not self.is_on


async def sales_allowed(session: AsyncSession) -> bool:
    """The owner's own switch, read from the platform also inside a shop's bot."""
    return (await get_setting(session, CHILD_SALES_KEY, REPRESENTATIVE_PLAN_DEFAULTS[CHILD_SALES_KEY], reseller_id=0)).strip().lower() in _ON


async def sales_values(session: AsyncSession, shop_id: int) -> dict[str, str]:
    return await get_setting_values(session, CHILD_SALES_DEFAULTS, reseller_id=int(shop_id))


async def is_automatic(session: AsyncSession, shop_id: int) -> bool:
    return (await sales_values(session, shop_id))[AUTO_KEY] in _ON


async def _is_active_level_one(session: AsyncSession, profile: ResellerProfile) -> bool:
    return bool(await session.scalar(
        select(OrgPrincipal.id).where(
            OrgPrincipal.reseller_profile_id == profile.id, OrgPrincipal.depth == DEPTH_ONE,
            OrgPrincipal.status == STATUS_ACTIVE,
        ).limit(1)
    ))


async def can_give(session: AsyncSession, profile: ResellerProfile) -> bool:
    """The representative is working and may have sub-representatives; the number and volume are checked apart."""
    return (
        await _is_active_level_one(session, profile)
        and not await subscription_stopped(session, profile)
        and await may_create_children(session, profile)
    )


async def open_shop(session: AsyncSession, shop_id: int | None) -> ResellerProfile | None:
    """The shop, while it sells at all; one that already bought renews here even when nothing is offered to others."""
    if not shop_id or not await sales_allowed(session):
        return None
    if (await sales_values(session, int(shop_id)))[SELL_KEY] not in _ON:
        return None
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)))
    if profile is None or not profile.pg_admin_username or not await can_give(session, profile):
        return None
    return profile


async def selling_shop(session: AsyncSession, shop_id: int | None) -> ResellerProfile | None:
    """The shop, when a customer of its bot may ask to become its sub-representative now."""
    profile = await open_shop(session, shop_id)
    return profile if profile is not None and await packages_of(session, int(profile.user_id), active_only=True) else None


async def _gap(
    session: AsyncSession, profile: ResellerProfile, *, is_allowed: bool, is_on: bool, reads_panel: bool
) -> str:
    """The first thing that keeps the packages from customers, in the order it has to be put right."""
    if not is_allowed:
        return NOT_ALLOWED_YET
    if (refusal := await creation_refusal(session, profile)) is not None:
        return refusal
    if not await can_give(session, profile):
        return SUBSCRIPTION_STOPPED
    if not is_on:
        return IS_TURNED_OFF
    packages = await packages_of(session, int(profile.user_id), active_only=True)
    if not packages:
        return NO_PACKAGE_ON
    if (refusal := await place_refusal(session, profile)) is not None:
        return refusal
    refusals = await misfits(session, profile, packages) if reads_panel else {}
    if len(refusals) < len(packages):
        return ""
    reasons = set(refusals.values())
    return reasons.pop() if len(reasons) == 1 else NOTHING_FITS


async def sales_state(
    session: AsyncSession, staff: Mapping[str, Any] | None, *, reads_panel: bool = True
) -> SalesState:
    """The signed-in representative's settings; without the panel, free volume is not part of the answer."""
    profile = await own_profile(session, staff)
    values, is_allowed = await sales_values(session, int(profile.user_id)), await sales_allowed(session)
    return SalesState(
        values=values, is_allowed=is_allowed, terms=await _terms(session, int(profile.user_id)),
        gap=await _gap(session, profile, is_allowed=is_allowed, is_on=values[SELL_KEY] in _ON, reads_panel=reads_panel),
    )


async def _terms(session: AsyncSession, shop_id: int) -> str:
    values = await get_setting_values(session, {TERMS_ON: "0", TERMS_TEXT: ""}, reseller_id=shop_id)
    return html.unescape(unpack_rich_text(values[TERMS_TEXT])[0] or "") if values[TERMS_ON] in _ON else ""


async def save_terms(session: AsyncSession, staff: Mapping[str, Any] | None, text: str) -> SalesState:
    """The signed-in representative's own terms for its customers' requests; an empty text asks nothing. Commits."""
    shop_id = int((await own_profile(session, staff)).user_id)
    clean = text.strip()
    if len(clean) > TERMS_MAX:
        raise ValueError(TERMS_TOO_LONG)
    # Sent to customers as Telegram HTML, so it is kept escaped.
    await set_settings_bulk(session, {TERMS_TEXT: html.escape(clean), TERMS_ON: "1" if clean else "0"}, reseller_id=shop_id)
    return await sales_state(session, staff)


async def save_sales(session: AsyncSession, staff: Mapping[str, Any] | None, values: Mapping[str, str]) -> SalesState:
    """Store the signed-in representative's own settings; unknown keys and values are refused. Commits."""
    shop_id = int((await own_profile(session, staff)).user_id)
    choices = {field.key: {value for value, _label in field.choices} for field in SALES_FIELDS}
    if any(key not in choices or value not in choices[key] for key, value in values.items()):
        raise ValueError(VALUE_INVALID)
    is_turned_on = values.get(SELL_KEY) == "1" and (await sales_values(session, shop_id))[SELL_KEY] not in _ON
    # One that was on before the owner closed the sales stays as it is, so the other settings can still be saved.
    if is_turned_on and not await sales_allowed(session):
        raise ValueError(NOT_ALLOWED_YET)
    await set_settings_bulk(session, dict(values), reseller_id=shop_id)
    return await sales_state(session, staff)
