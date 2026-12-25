"""A shop's invite gift: who may manage it, and its settings.

The invite gift gives the inviter and the invited friend volume, days or a new service of a chosen
plan after the friend's first purchase, or, with ``on_signup``, as soon as the friend joins. Settings are per shop (``shop_id`` None is the platform) and every read and write takes
the shop from the signed-in staff (``referral_gift_scope``), never from a form field.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.authz import authz_from_staff, can_shop
from app.services.gift_plans import PLAN_ID_MAX, gift_plan
from app.services.numbers import parse_int
from app.services.shop_scope import is_platform_admin, shop_owner_id
from app.services.users import get_setting_values, set_settings_bulk

REFERRAL_GIFT_PERMISSION = "referral_gifts"

# The pack kinds of service_addons, which applies a gift like a pack; this module stays free of its imports.
KIND_VOLUME = "volume"
KIND_DURATION = "duration"
KINDS: tuple[str, ...] = (KIND_VOLUME, KIND_DURATION)
KIND_UNITS: dict[str, str] = {KIND_VOLUME: "گیگابایت", KIND_DURATION: "روز"}
# A whole new service of a chosen plan; its amount is the plan id where a setting stores one number.
KIND_SERVICE = "service"
SIDE_KINDS: tuple[str, ...] = (*KINDS, KIND_SERVICE)

# Upper bounds that stop a typing slip from giving away a whole service.
MAX_AMOUNT: dict[str, int] = {KIND_VOLUME: 500, KIND_DURATION: 365, KIND_SERVICE: PLAN_ID_MAX}
MAX_MIN_ORDER = 2_000_000_000
MAX_HOLD_HOURS = 24 * 90
MAX_EXPIRE_DAYS = 365
MAX_MONTHLY_CAP = 1_000
DEFAULT_HOLD_HOURS = 48
DEFAULT_EXPIRE_DAYS = 30
DEFAULT_MONTHLY_CAP = 10

KEY_PREFIX = "referral_gift_"
STORED_DEFAULTS: dict[str, str] = {
    "enabled": "0",
    "inviter_kind": KIND_VOLUME,
    "inviter_amount": "0",
    "invitee_kind": KIND_VOLUME,
    "invitee_amount": "0",
    "min_order": "0",
    "hold_hours": str(DEFAULT_HOLD_HOURS),
    "expire_days": str(DEFAULT_EXPIRE_DAYS),
    "monthly_cap": str(DEFAULT_MONTHLY_CAP),
    "on_signup": "0",
}


@dataclass(frozen=True, slots=True)
class GiftSide:
    """What one side of the invite gets; ``amount`` 0 means this side gets nothing."""

    kind: str
    amount: int


@dataclass(frozen=True, slots=True)
class ReferralGiftSettings:
    enabled: bool
    inviter: GiftSide
    invitee: GiftSide
    min_order_amount: int
    hold_hours: int
    expire_days: int
    monthly_cap: int
    # Give the gifts when the friend joins through the invite, without waiting for a purchase.
    on_signup: bool = False

    @property
    def gives_anything(self) -> bool:
        return self.enabled and (self.inviter.amount > 0 or self.invitee.amount > 0)


DEFAULTS = ReferralGiftSettings(
    enabled=False,
    inviter=GiftSide(KIND_VOLUME, 0),
    invitee=GiftSide(KIND_VOLUME, 0),
    min_order_amount=0,
    hold_hours=DEFAULT_HOLD_HOURS,
    expire_days=DEFAULT_EXPIRE_DAYS,
    monthly_cap=DEFAULT_MONTHLY_CAP,
)


def referral_gift_scope(staff: Mapping[str, Any]) -> int | None:
    """Shop whose invite gift ``staff`` manages (``None`` = platform); raises ``PermissionError``."""
    if is_platform_admin(dict(staff)):
        return None
    if not can_shop(authz_from_staff(staff), REFERRAL_GIFT_PERMISSION):
        raise PermissionError("دسترسی مدیریت هدیهٔ دعوت ندارید")
    shop_id = shop_owner_id(dict(staff))
    if shop_id is None:
        raise PermissionError("حساب شما به فروشگاه متصل نیست")
    return shop_id


def bounded_int(raw: object, *, label: str, upper: int, default: int = 0) -> int:
    """A whole number from a form or a setting; raises ``ValueError`` (safe to show) when out of range."""
    if isinstance(raw, bool):
        raise ValueError(f"«{label}» باید عدد باشد")
    text = str(raw if raw is not None else "").strip()
    if not text:
        return default
    try:
        value = parse_int(text)
    except ValueError:
        raise ValueError(f"«{label}» باید عدد باشد") from None
    if value < 0 or value > upper:
        raise ValueError(f"«{label}» خارج از محدودهٔ مجاز است")
    return value


def _kind(raw: object) -> str:
    value = str(raw or "").strip()
    return value if value in SIDE_KINDS else KIND_VOLUME


def gift_side(kind: object, amount: object, *, label: str, plan: object = None) -> GiftSide:
    """One side from the form; a service side takes its plan from ``plan`` (empty: no gift)."""
    side_kind = _kind(kind)
    raw = plan if side_kind == KIND_SERVICE else amount
    return GiftSide(side_kind, bounded_int(raw, label=label, upper=MAX_AMOUNT[side_kind]))


def _is_on(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "on", "yes"}


def _safe_int(raw: str, *, upper: int, default: int) -> int:
    """A stored number; a value that no longer fits falls back to the default instead of failing."""
    try:
        return bounded_int(raw, label="", upper=upper, default=default)
    except ValueError:
        return default


def _safe_side(kind: str, amount: str) -> GiftSide:
    side_kind = _kind(kind)
    return GiftSide(side_kind, _safe_int(amount, upper=MAX_AMOUNT[side_kind], default=0))


async def load_settings(session: AsyncSession, shop_id: int | None) -> ReferralGiftSettings:
    # 0 pins the platform's settings; None would read the settings of the bot in use.
    stored = await get_setting_values(
        session, {KEY_PREFIX + name: default for name, default in STORED_DEFAULTS.items()}, reseller_id=shop_id or 0
    )
    # An emptied setting counts as its default.
    raw = {name: stored[KEY_PREFIX + name] or default for name, default in STORED_DEFAULTS.items()}
    return ReferralGiftSettings(
        enabled=_is_on(raw["enabled"]),
        inviter=_safe_side(raw["inviter_kind"], raw["inviter_amount"]),
        invitee=_safe_side(raw["invitee_kind"], raw["invitee_amount"]),
        min_order_amount=_safe_int(raw["min_order"], upper=MAX_MIN_ORDER, default=0),
        hold_hours=_safe_int(raw["hold_hours"], upper=MAX_HOLD_HOURS, default=DEFAULT_HOLD_HOURS),
        expire_days=max(1, _safe_int(raw["expire_days"], upper=MAX_EXPIRE_DAYS, default=DEFAULT_EXPIRE_DAYS)),
        monthly_cap=_safe_int(raw["monthly_cap"], upper=MAX_MONTHLY_CAP, default=DEFAULT_MONTHLY_CAP),
        on_signup=_is_on(raw["on_signup"]),
    )


def settings_from_form(form: Mapping[str, Any]) -> ReferralGiftSettings:
    """The submitted settings; raises ``ValueError`` (safe to show)."""
    settings = ReferralGiftSettings(
        enabled=bool(form.get("enabled")),
        inviter=gift_side(form.get("inviter_kind"), form.get("inviter_amount"), label="هدیهٔ دعوت‌کننده",
                          plan=form.get("inviter_plan")),
        invitee=gift_side(form.get("invitee_kind"), form.get("invitee_amount"), label="هدیهٔ دوست دعوت‌شده",
                          plan=form.get("invitee_plan")),
        min_order_amount=bounded_int(form.get("min_order"), label="حداقل خرید", upper=MAX_MIN_ORDER),
        hold_hours=bounded_int(form.get("hold_hours"), label="دورهٔ انتظار", upper=MAX_HOLD_HOURS,
                               default=DEFAULT_HOLD_HOURS),
        expire_days=bounded_int(form.get("expire_days"), label="مهلت استفاده", upper=MAX_EXPIRE_DAYS,
                                default=DEFAULT_EXPIRE_DAYS),
        monthly_cap=bounded_int(form.get("monthly_cap"), label="سقف ماهانهٔ هر دعوت‌کننده",
                                upper=MAX_MONTHLY_CAP, default=DEFAULT_MONTHLY_CAP),
        on_signup=bool(form.get("on_signup")),
    )
    if settings.expire_days < 1:
        raise ValueError("«مهلت استفاده» باید دست‌کم یک روز باشد")
    return settings


async def save_settings(session: AsyncSession, shop_id: int | None, settings: ReferralGiftSettings) -> None:
    """Store the shop's settings; a service side's plan must be one the shop can give now."""
    for side in (settings.inviter, settings.invitee):
        if side.kind == KIND_SERVICE and side.amount > 0:
            await gift_plan(session, shop_id, side.amount)
    values = {
        "enabled": "1" if settings.enabled else "0",
        "inviter_kind": settings.inviter.kind,
        "inviter_amount": str(settings.inviter.amount),
        "invitee_kind": settings.invitee.kind,
        "invitee_amount": str(settings.invitee.amount),
        "min_order": str(settings.min_order_amount),
        "hold_hours": str(settings.hold_hours),
        "expire_days": str(settings.expire_days),
        "monthly_cap": str(settings.monthly_cap),
        "on_signup": "1" if settings.on_signup else "0",
    }
    await set_settings_bulk(session, {KEY_PREFIX + k: v for k, v in values.items()}, reseller_id=shop_id or 0)
