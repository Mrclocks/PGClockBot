"""The bot's club screens as rich messages: overview, rewards, my discounts, points history, invite stats.

Builders only: the handlers load the data and keep the text screens as the fallback. Rich values are
plain text that Telegram never parses as markup, so staff-typed names stay exactly as written.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from aiogram.types import InputRichMessage

from app.services.date_display import format_date
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits
from app.services.prize_gifts import typed_prize_value
from app.services.rich_report import RichGrid, RichSection, Verbatim, build_rich_report

NO_EXPIRY = "بدون انقضا"
NO_CAP = "بدون سقف"


def club_home_rich(title: str, *, points: int, tier: str, to_next: int | None, invites: int,
                   month_points: int) -> InputRichMessage:
    rows: list[tuple[str, Any]] = [("⭐ امتیاز شما", str(points)), ("🏅 سطح", Verbatim(tier or "—"))]
    if to_next is not None:
        rows.append(("📈 تا سطح بعد", f"{to_next} امتیاز"))
    rows += [("👥 دعوت‌های موفق", str(invites)), ("📅 امتیاز این ماه", str(month_points))]
    return build_rich_report(title, [RichSection(rows=rows)])


def rewards_rich(rewards: Sequence[Any], points: int, type_labels: dict[str, str]) -> InputRichMessage:
    sections = [RichSection(rows=[("⭐ امتیاز فعلی", str(points))])]
    if not rewards:
        sections.append(RichSection(text="هنوز جایزه‌ای تعریف نشده است."))
        return build_rich_report("🎁 جوایز", sections)
    grid = RichGrid(
        header=["جایزه", "نوع و مقدار", "هزینه (امتیاز)"],
        rows=[[r.name or "—", typed_prize_value(type_labels.get(r.reward_type, r.reward_type), r.reward_type, r.reward_value),
               str(r.points_cost)] for r in rewards],
        text_columns=frozenset({0, 1}),
    )
    sections.append(RichSection(grid=grid))
    notes = [f"{r.name}: {r.description.strip()}" for r in rewards if (r.description or "").strip()]
    if notes:
        sections.append(RichSection(heading="توضیحات", lines=notes))
    return build_rich_report("🎁 جوایز", sections)


def discounts_rich(entitlements: Sequence[Any], currency: str) -> InputRichMessage:
    """One section per discount; its code is tap-to-copy for the checkout."""
    if not entitlements:
        return build_rich_report("🏷 تخفیف‌های من", [RichSection(
            text="تخفیف فعالی ندارید. از بخش جوایز یک تخفیف بازخرید کنید.")])
    sections = []
    for e in entitlements:
        min_purchase = format_toman(int(e.min_purchase_toman), currency) if int(e.min_purchase_toman or 0) > 0 else "—"
        cap = format_toman(int(e.max_discount_toman), currency) if e.max_discount_toman is not None else NO_CAP
        sections.append(RichSection(heading=f"{to_fa_digits(e.percent)}٪ تخفیف", rows=[
            ("کد", Verbatim(e.code or "—", code=True)),
            ("حداقل خرید", min_purchase),
            ("سقف تخفیف", cap),
            ("انقضا", format_date(e.expires_at) if e.expires_at else NO_EXPIRY),
        ]))
    sections.append(RichSection(text="در صفحهٔ پرداخت سفارش، کد را وارد کنید."))
    return build_rich_report("🏷 تخفیف‌های من", sections)


def history_rich(rows: Sequence[Any], points: int) -> InputRichMessage:
    sections = []
    if rows:
        sections.append(RichSection(grid=RichGrid(
            header=["تاریخ", "تغییر", "شرح"],
            rows=[[format_date(t.created_at) if t.created_at else "—",
                   f"{'+' if t.amount >= 0 else ''}{t.amount}", t.description or t.tx_type or "—"] for t in rows],
            text_columns=frozenset({2}),
        )))
    else:
        sections.append(RichSection(text="تاریخچه‌ای نیست."))
    sections.append(RichSection(rows=[("موجودی فعلی", str(points))]))
    return build_rich_report("📜 تاریخچه امتیاز", sections)


def referral_stats_rich(stats: dict) -> InputRichMessage:
    return build_rich_report("📊 آمار دعوت", [RichSection(rows=[
        ("👤 کل دعوت‌شده‌ها", str(stats["total"])),
        ("✅ واجد شرایط", str(stats["qualified"])),
        ("⭐ امتیاز کسب‌شده", str(stats["earned_points"])),
    ])])
