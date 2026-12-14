"""The short status on the admin and shop panel homes: today's sales and setup gaps that stop sales."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.dashboard_trend import today_summary
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits
from app.services.quick_switches import PAYMENT_METHOD_KEYS
from app.services.users import on

PAYMENTS_OFF_LINE = "⚠️ هیچ روش پرداختی روشن نیست؛ از «⚙️ تنظیمات ← 💳 پرداخت» یکی را روشن کنید."
SHOP_PAYMENTS_OFF_LINE = "⚠️ هیچ روش پرداختی روشن نیست؛ از «⚙️ تنظیمات فروشگاه ← پرداخت» یکی را روشن کنید."


def payments_blocked(ui: dict[str, str]) -> bool:
    """True while every payment method is off, so no customer can buy anything."""
    return not any(on(ui.get(key)) for key in PAYMENT_METHOD_KEYS)


def today_line(*, orders: int, revenue: int) -> str:
    """«امروز: N فروش · X تومان»; zero sales still show so the line never jumps."""
    return f"📅 امروز: {to_fa_digits(orders)} فروش · {to_fa_digits(format_toman(revenue))}"


async def admin_home_lines(session: AsyncSession, ui: dict[str, str]) -> list[str]:
    """Lines under the admin home heading: today's platform sales, then any setup gap that blocks sales."""
    summary = await today_summary(session, reseller_id=None)
    lines = [today_line(orders=summary["orders"], revenue=summary["revenue"])]
    if payments_blocked(ui):
        lines.append(PAYMENTS_OFF_LINE)
    return lines


async def shop_home_lines(session: AsyncSession, ui: dict[str, str], *, shop_id: int, show_sales: bool) -> list[str]:
    """Lines under the shop panel heading: this shop's sales today for staff who may see them, then setup gaps."""
    lines: list[str] = []
    if show_sales:
        summary = await today_summary(session, reseller_id=shop_id)
        lines.append(today_line(orders=summary["orders"], revenue=summary["revenue"]))
    if payments_blocked(ui):
        lines.append(SHOP_PAYMENTS_OFF_LINE)
    return lines
