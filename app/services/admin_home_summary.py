"""The short status the owner reads on the admin home: today's sales and setup gaps that stop sales."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.dashboard_trend import today_summary
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits
from app.services.quick_switches import PAYMENT_METHOD_KEYS
from app.services.users import on

PAYMENTS_OFF_LINE = "⚠️ هیچ روش پرداختی روشن نیست؛ از «⚙️ تنظیمات ← 💳 پرداخت» یکی را روشن کنید."


def payments_blocked(ui: dict[str, str]) -> bool:
    """True while every payment method is off, so no customer can buy anything."""
    return not any(on(ui.get(key)) for key in PAYMENT_METHOD_KEYS)


def today_line(*, orders: int, revenue: int) -> str:
    """«امروز: N فروش · X تومان» for the platform; zero sales still show so the line never jumps."""
    return f"📅 امروز: {to_fa_digits(orders)} فروش · {to_fa_digits(format_toman(revenue))}"


async def admin_home_lines(session: AsyncSession, ui: dict[str, str]) -> list[str]:
    """Lines under the admin home heading: today's platform sales, then any setup gap that blocks sales."""
    summary = await today_summary(session, reseller_id=None)
    lines = [today_line(orders=summary["orders"], revenue=summary["revenue"])]
    if payments_blocked(ui):
        lines.append(PAYMENTS_OFF_LINE)
    return lines
