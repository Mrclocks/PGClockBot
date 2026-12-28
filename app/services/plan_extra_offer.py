"""What a customer plan lets its buyers add later: extra volume and time, at the plan's own rates.

The web plan form sets the switch, the price of one GB and of one month, and the pack sizes on
offer (``service_addons``). The bot edits the same settings one at a time; every save rebuilds
the plan's packs through the web form's own code, so a price change also re-prices the packs and
switching the offer off removes them. A pack keeps its button colour while its size stays.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan
from app.services.numbers import normalize_digits, parse_int, to_fa_digits
from app.services.plans_catalog import require_catalog_owner_id
from app.services.service_addons import (
    KIND_DURATION,
    KIND_VOLUME,
    MAX_EXTRA_MONTHS,
    MAX_PLAN_SCOPED_PACKS_PER_KIND,
    MAX_PRICE,
    apply_plan_extra_rates_from_form,
    list_packs_for_plan,
    plan_duration_months_for_form,
    replace_plan_scoped_packs_from_form,
)
from app.services.shop_scope import ShopScopeError

MAX_PACK_GB = 100_000
INHERIT_STYLE = "inherit"
SIZE_SEPARATORS = re.compile(r"[,،\s]+")


@dataclass(frozen=True, slots=True)
class ExtraOffer:
    allow: bool
    gb_price: int
    month_price: int
    volume_gb: tuple[int, ...] = ()
    months: tuple[int, ...] = ()
    # Button colour of each pack size, so a rebuild keeps them.
    volume_styles: dict[int, str] = field(default_factory=dict)
    month_styles: dict[int, str] = field(default_factory=dict)


class _OfferForm:
    """The web form's fields, as ``service_addons`` reads them."""

    def __init__(self, offer: ExtraOffer) -> None:
        self._single = {
            "allow_buy_extra": "1" if offer.allow else "",
            "extra_gb_price": str(offer.gb_price),
            "extra_month_price": str(offer.month_price),
        }
        self._lists = {
            "plan_vol_amount": [str(gb) for gb in offer.volume_gb],
            "plan_vol_style": [offer.volume_styles.get(gb, INHERIT_STYLE) for gb in offer.volume_gb],
            "plan_dur_amount": [str(month) for month in offer.months],
            "plan_dur_style": [offer.month_styles.get(month, INHERIT_STYLE) for month in offer.months],
        }

    def get(self, key: str, default: Any = None) -> Any:
        return self._single.get(key, default)

    def getlist(self, key: str) -> list[str]:
        return list(self._lists.get(key, []))


def plan_owner_matches(plan: Plan, staff: dict[str, Any]) -> bool:
    """True when ``plan`` is in the catalog ``staff`` edits (the platform's or one shop's)."""
    try:
        owner_id = require_catalog_owner_id(staff)
    except ShopScopeError:
        return False
    return (plan.owner_reseller_id or None) == owner_id and not plan.is_trial


async def load_extra_offer(session: AsyncSession, plan: Plan) -> ExtraOffer:
    packs = await list_packs_for_plan(
        session, plan_id=int(plan.id), reseller_id=plan.owner_reseller_id or None, active_only=False
    )
    volume = [pack for pack in packs if pack.kind == KIND_VOLUME]
    duration = [pack for pack in packs if pack.kind == KIND_DURATION]
    return ExtraOffer(
        allow=bool(plan.allow_buy_extra),
        gb_price=int(plan.extra_gb_price or 0),
        month_price=int(plan.extra_month_price or 0),
        volume_gb=tuple(int(pack.amount) for pack in volume),
        months=tuple(plan_duration_months_for_form(pack) for pack in duration),
        volume_styles={int(pack.amount): pack.button_style for pack in volume if pack.button_style},
        month_styles={plan_duration_months_for_form(pack): pack.button_style for pack in duration if pack.button_style},
    )


async def save_extra_offer(session: AsyncSession, staff: dict[str, Any], plan: Plan, offer: ExtraOffer) -> None:
    """Store ``offer`` on ``plan`` and rebuild its packs; does not commit."""
    if not plan_owner_matches(plan, staff):
        raise ValueError("پلن متعلق به این فروشگاه نیست")
    apply_plan_extra_rates_from_form(plan, _OfferForm(offer))
    await replace_plan_scoped_packs_from_form(session, staff, plan_id=int(plan.id), form=_OfferForm(offer))


def parse_price(text: str | None) -> int:
    try:
        price = parse_int(text)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("قیمت را با عدد صحیح بفرستید.") from None
    if price < 0 or price > MAX_PRICE:
        raise ValueError("قیمت باید بین ۰ و ۲ میلیارد تومان باشد.")
    return int(price)


def parse_sizes(text: str | None, *, maximum: int) -> tuple[int, ...]:
    """«۱۰، ۲۰، ۵۰» → (10, 20, 50): whole numbers, no repeats, at most the packs a plan may have; «0» → none."""
    # normalize_digits drops commas and spaces, so split on them first.
    parts = [normalize_digits(part) for part in SIZE_SEPARATORS.split(text or "") if part.strip()]
    if parts in ([], ["0"]):
        return ()
    sizes: list[int] = []
    for part in parts:
        if not part.isdigit():
            raise ValueError("مقدارها را با عدد صحیح و جدا با ویرگول بفرستید؛ مثلاً ۱۰، ۲۰، ۵۰")
        size = int(part)
        if size <= 0 or size > maximum:
            raise ValueError(f"هر مقدار باید بین ۱ و {maximum} باشد.")
        if size not in sizes:
            sizes.append(size)
    if len(sizes) > MAX_PLAN_SCOPED_PACKS_PER_KIND:
        raise ValueError(f"حداکثر {to_fa_digits(MAX_PLAN_SCOPED_PACKS_PER_KIND)} بسته مجاز است.")
    return tuple(sorted(sizes))


def with_change(offer: ExtraOffer, code: str, text: str | None) -> ExtraOffer:
    """``offer`` with one typed setting changed; ``ValueError`` carries the message to show."""
    if code == "gbp":
        return replace(offer, gb_price=parse_price(text))
    if code == "mop":
        return replace(offer, month_price=parse_price(text))
    if code == "vol":
        return replace(offer, volume_gb=parse_sizes(text, maximum=MAX_PACK_GB))
    if code == "dur":
        return replace(offer, months=parse_sizes(text, maximum=MAX_EXTRA_MONTHS))
    raise ValueError("این مقدار قابل ویرایش نیست.")


def offer_lines(offer: ExtraOffer, *, sizes: Sequence[str] = ("گیگ", "ماه")) -> list[str]:
    """The settings as the offer screen shows them."""
    volume = "، ".join(f"{gb} {sizes[0]}" for gb in offer.volume_gb) or "—"
    months = "، ".join(f"{month} {sizes[1]}" for month in offer.months) or "—"
    return [
        "خرید حجم/زمان اضافه: <b>" + ("فعال" if offer.allow else "خاموش") + "</b>",
        f"قیمت هر گیگ: <b>{offer.gb_price:,}</b> تومان · بسته‌ها: {volume}",
        f"قیمت هر ماه: <b>{offer.month_price:,}</b> تومان · بسته‌ها: {months}",
    ]
