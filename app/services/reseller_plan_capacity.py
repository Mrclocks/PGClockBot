"""The capacity and renewal numbers of a reseller (agency) subscription plan.

A subscription plan grants its reseller a PasarGuard admin with a volume, a user count and a
period, and renews at its own price. The web panel's plan form and the bot's plan card set these
numbers; both check them here, including the single-package guard of a limited install, whose
own PasarGuard account caps what one plan may grant.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerPlan
from app.services.formatting import format_bytes, format_number, format_toman
from app.services.numbers import to_fa_digits
from app.services.pg_admin_subscription import PLAN_KIND_SUBSCRIPTION, plan_kind_of
from app.services.pg_quota import load_staff_limit_snapshot

GIB = 1024**3


@dataclass(frozen=True, slots=True)
class CapacityField:
    """One editable number of a subscription plan."""

    attribute: str
    label: str
    prompt: str
    maximum: int
    # Volume and users count against a limited install's own PasarGuard caps.
    owner_capped: bool = False


# Short codes travel in callback data; the order is the order of the plan card's buttons.
CAPACITY_FIELDS: dict[str, CapacityField] = {
    "gb": CapacityField("included_gb", "📦 حجم (گیگ)", "حجم پلن به گیگابایت (۰ = نامحدود):", 1_000_000, True),
    "users": CapacityField("included_users", "👥 تعداد کاربر", "تعداد کاربر پلن (۰ = نامحدود):", 1_000_000, True),
    "days": CapacityField("duration_days", "⏳ مدت (روز)", "مدت پلن به روز (۰ = بدون انقضا):", 36_500),
    "renew": CapacityField(
        "renew_price", "🔁 قیمت تمدید", "قیمت تمدید به تومان (۰ = همان قیمت ورود):", 2_000_000_000
    ),
}


def has_capacity_fields(plan: ResellerPlan | None) -> bool:
    """Only a standard subscription plan has its own capacity; packs and «ظرفیت فعلی» do not."""
    return plan is not None and plan_kind_of(plan) == PLAN_KIND_SUBSCRIPTION


async def validate_reseller_plan_capacity(
    staff: dict[str, Any],
    *,
    included_gb: int = 0,
    included_users: int = 0,
    addon_gb: int = 0,
    addon_users: int = 0,
    session: AsyncSession | None = None,
) -> None:
    """Single-package guard for limited installs: one plan may not grant more than the owner's own caps."""
    snapshot = await load_staff_limit_snapshot(staff, session=session)
    if not snapshot.get("restricted"):
        return
    total_gb = max(0, int(included_gb or 0)) + max(0, int(addon_gb or 0))
    total_users = max(0, int(included_users or 0)) + max(0, int(addon_users or 0))
    cap_gb = snapshot.get("account_data_limit")
    cap_users = snapshot.get("max_users")
    if cap_gb is not None and cap_gb > 0 and total_gb * GIB > int(cap_gb):
        raise ValueError(f"ظرفیت این پلن از سقف حجم ادمین اصلی بیشتر است (حداکثر {format_bytes(cap_gb)})")
    if cap_users is not None and cap_users > 0 and total_users > int(cap_users):
        raise ValueError(f"ظرفیت این پلن از سقف کاربر ادمین اصلی بیشتر است (حداکثر {to_fa_digits(int(cap_users))})")


async def set_capacity_field(
    session: AsyncSession,
    plan: ResellerPlan,
    code: str,
    value: int,
    *,
    staff: dict[str, Any] | None,
) -> None:
    """Set one capacity number of ``plan``; ``ValueError`` carries the message to show.

    ``staff`` is the acting owner, required for the fields an install's own caps limit.
    """
    field = CAPACITY_FIELDS.get(code)
    if field is None:
        raise ValueError("این مقدار قابل ویرایش نیست.")
    if not has_capacity_fields(plan):
        raise ValueError("این مقدار فقط برای پلن اشتراک نمایندگی است.")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > field.maximum:
        raise ValueError(f"عددی بین ۰ و {format_number(field.maximum)} بفرستید.")
    if field.owner_capped:
        if staff is None:
            raise ValueError("سقف ظرفیت ادمین اصلی بررسی نشد؛ دوباره تلاش کنید.")
        gb = value if code == "gb" else int(getattr(plan, "included_gb", 0) or 0)
        users = value if code == "users" else int(getattr(plan, "included_users", 0) or 0)
        await validate_reseller_plan_capacity(staff, included_gb=gb, included_users=users, session=session)
    setattr(plan, field.attribute, value)


def capacity_summary(plan: ResellerPlan, *, currency: str) -> list[str]:
    """Lines for the plan card: what the plan grants and what renewing costs."""
    gb = int(getattr(plan, "included_gb", 0) or 0)
    users = int(getattr(plan, "included_users", 0) or 0)
    days = int(getattr(plan, "duration_days", 0) or 0)
    renew = int(getattr(plan, "renew_price", 0) or 0)
    return [
        "حجم: <b>" + (f"{format_number(gb)} گیگ" if gb else "نامحدود") + "</b> · "
        "کاربر: <b>" + (format_number(users) if users else "نامحدود") + "</b> · "
        "مدت: <b>" + (f"{format_number(days)} روز" if days else "بدون انقضا") + "</b>",
        "قیمت تمدید: <b>" + (format_toman(renew, currency) if renew else "همان قیمت ورود") + "</b>",
    ]
