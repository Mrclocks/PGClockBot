"""«🤝 سرویس نمایندگی»: a reseller's PasarGuard account, capacity and subscription, as text and rich.

The rows are read once (plan, live PasarGuard overview, saved subscription) and then drawn either
as the Telegram HTML card or as a rich message with one table split into three sections.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field

from aiogram.types import InputRichMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.billing import is_payg
from app.services.formatting import copyable, format_expire_short, format_message, info_block, kv_line
from app.services.pg_admin_subscription import get_subscription
from app.services.pg_overview import build_reseller_pg_overview
from app.services.reseller_capacity import load_reseller_plan
from app.services.rich_report import RichSection, Verbatim, build_rich_report
from app.services.volume_allocation import subscription_ceiling_gb

TITLE = "🤝 سرویس نمایندگی"
ACCOUNT = "🛡 حساب"
CAPACITY = "📦 ظرفیت"
SUBSCRIPTION = "🗂 اشتراک"
_SECTIONS = (ACCOUNT, CAPACITY, SUBSCRIPTION)
LIVE_READ_FAILED = "خواندن ظرفیت از پاسارگارد ممکن نشد"


@dataclass(frozen=True, slots=True)
class CardRow:
    section: str
    emoji: str
    label: str
    value: str
    # Names and errors keep their own digits; ``code`` is tap-to-copy.
    verbatim: bool = False
    code: bool = False


@dataclass(slots=True)
class ResellerServiceCard:
    rows: list[CardRow] = field(default_factory=list)

    def add(self, section: str, emoji: str, label: str, value: object, **flags: bool) -> None:
        self.rows.append(CardRow(section, emoji, label, str(value) if value not in (None, "") else "—", **flags))


async def load_reseller_service_card(session: AsyncSession, profile) -> ResellerServiceCard:
    uname = (profile.pg_admin_username or "").strip()
    plan = await load_reseller_plan(session, profile)
    staff = {
        "role": "reseller",
        "bot_user_id": int(profile.user_id),
        "reseller_profile_id": int(profile.id),
        "pg_admin_username": uname,
        "pg_role_id": getattr(profile, "pg_role_id", None),
    }
    overview = await build_reseller_pg_overview(staff, session=session)
    sub = await get_subscription(session, uname) if uname else None

    card = ResellerServiceCard()
    card.add(ACCOUNT, "🛡", "ادمین پاسارگارد", uname, verbatim=True, code=bool(uname))
    if plan is not None:
        card.add(ACCOUNT, "💎", "پلن", plan.name, verbatim=True)
    card.add(ACCOUNT, "💳", "حالت صورتحساب", "PAYG" if is_payg(profile) else "اشتراک ثابت")
    _add_overview(card, overview)
    if sub is not None:
        _add_subscription(card, sub, plan)
    return card


def _add_overview(card: ResellerServiceCard, overview: dict) -> None:
    if not overview.get("ready"):
        error = (overview.get("error") or "").strip() or LIVE_READ_FAILED
        card.add(CAPACITY, "⚠️", "ظرفیت زنده", error, verbatim=True)
        return
    card.add(ACCOUNT, "📶", "وضعیت", overview.get("status_label") or overview.get("status"))
    traffic = overview.get("traffic") or {}
    if traffic:
        card.add(CAPACITY, "📦", "حجم", traffic.get("ratio_text") or traffic.get("used_text"))
        if traffic.get("has_limit") and traffic.get("remain_text"):
            card.add(CAPACITY, "📉", "باقی‌مانده حجم", traffic["remain_text"])
    users = overview.get("users") or {}
    if users:
        card.add(CAPACITY, "👥", "کاربران", users.get("ratio_text") or users.get("used_text"))
        if users.get("has_limit") and users.get("remain_text"):
            card.add(CAPACITY, "🔢", "ظرفیت کاربر باقی‌مانده", users["remain_text"])
    if overview.get("lifetime_text"):
        card.add(CAPACITY, "♾", "مصرف کل", overview["lifetime_text"])
    if overview.get("role_name"):
        card.add(ACCOUNT, "🎭", "نقش", overview["role_name"], verbatim=True)


def _add_subscription(card: ResellerServiceCard, sub, plan) -> None:
    base = int(getattr(sub, "base_gb", 0) or 0)
    extra = int(getattr(sub, "extra_gb_purchased", 0) or 0)
    carried = int(getattr(sub, "carried_gb", 0) or 0)
    plan_included = int(getattr(plan, "included_gb", 0) or 0) if plan is not None else 0
    total = subscription_ceiling_gb(base_gb=base, extra_gb=extra + carried, plan_included_gb=plan_included)
    if total:
        card.add(SUBSCRIPTION, "🗂", "سقف اشتراک", f"{total} گیگ")
        if extra or carried:
            shown_base = base if base > 0 else plan_included
            if shown_base > 0:
                card.add(SUBSCRIPTION, "📌", "سقف پایه", f"{shown_base} گیگ")
        if extra:
            card.add(SUBSCRIPTION, "➕", "حجم اضافه خریداری‌شده", f"{extra} گیگ")
        if carried > 0:
            card.add(SUBSCRIPTION, "↪️", "حجم منتقل‌شده از دورهٔ قبل", f"{carried} گیگ")
        elif carried:
            card.add(SUBSCRIPTION, "↪️", "مصرف زیرمجموعهٔ حذف‌شده در این دوره", f"{-carried} گیگ")
    expires_at = getattr(sub, "expires_at", None)
    if expires_at is not None:
        card.add(SUBSCRIPTION, "🗓", "انقضای اشتراک", format_expire_short(expires_at))


def reseller_service_card_text(card: ResellerServiceCard) -> str:
    """The Telegram HTML card, rows in the order they were read."""
    lines = [kv_line(row.emoji, row.label, _html_value(row)) for row in card.rows]
    return format_message(TITLE, info_block(lines))


def reseller_service_card_rich(card: ResellerServiceCard) -> InputRichMessage:
    """One table, its rows grouped under the account, capacity and subscription headings."""
    sections = [
        RichSection(heading=name, rows=[(f"{r.emoji} {r.label}", _rich_value(r)) for r in card.rows if r.section == name])
        for name in _SECTIONS
    ]
    return build_rich_report(TITLE, [s for s in sections if s.rows])


def _html_value(row: CardRow) -> str:
    if row.code and row.value != "—":
        return copyable(row.value)
    return html.escape(row.value)


def _rich_value(row: CardRow) -> str | Verbatim:
    return Verbatim(row.value, code=row.code) if row.verbatim else row.value
