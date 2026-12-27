"""Reads the usage cap a representative chose for itself; ``payg_usage_cap`` changes it."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.payg_settings import PAYG_NOTICE_DEFAULTS, USAGE_CAP

BYTES_PER_GB = 1024**3
# ``ResellerProfile.billing_suspend_reason`` of a shop its own cap stopped; NULL means an empty wallet.
CUT_BY_CAP = "cap"
CUT_MESSAGE = "سقف مصرف این فروشگاه پر شده است؛ برای ادامه، سقف را در «گزارش مصرف» عوض کنید یا بردارید"
NO_CAP: dict[str, Any] = {
    "usage_cap_gb": None, "usage_cap_used_bytes": 0, "usage_cap_counter_bytes": None, "usage_cap_warned": False,
}


async def caps_enabled(session: AsyncSession) -> bool:
    """The owner's switch: off, no cap is counted and no shop stays cut by one."""
    # Local import: users.py reads the settings defaults of the PAYG group from modules next to this one.
    from app.services.users import get_setting

    return (await get_setting(session, USAGE_CAP, PAYG_NOTICE_DEFAULTS[USAGE_CAP])) == "1"


def is_cut_by_cap(profile: ResellerProfile) -> bool:
    return profile.billing_suspended_at is not None and profile.billing_suspend_reason == CUT_BY_CAP


def suspension_text(profile: ResellerProfile) -> str:
    """Why the shop is stopped, for the representative."""
    return "سقف مصرف پر شده و سرویس‌ها قطع‌اند" if is_cut_by_cap(profile) else "حساب به‌خاطر موجودی صفر مسدود است"


def is_cap_reached(profile: ResellerProfile) -> bool:
    cap = int(profile.usage_cap_gb or 0)
    return cap > 0 and int(profile.usage_cap_used_bytes or 0) >= cap * BYTES_PER_GB
