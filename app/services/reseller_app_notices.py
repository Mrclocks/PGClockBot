"""Staff notice for a paid reseller application: who paid, for which plan, and what happened next."""

from __future__ import annotations

import html

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotUser, Order, ResellerApplication, ResellerApplicationStatus, ResellerPlan
from app.services.formatting import format_toman, format_user_label, info_block, kv_line
from app.services.resellers import reseller_billing_mode_label, reseller_plan_mode_of

APPROVED_TITLE = "✅ نمایندگی فعال شد"
PENDING_TITLE = "🤝 درخواست نمایندگی پرداخت‌شده"
AUTO_APPROVED_NOTE = "(تأیید خودکار پس از پرداخت)"
AWAITING_REVIEW_NOTE = "منتظر تأیید شما"
OUTCOME_UNKNOWN_NOTE = (
    "نتیجهٔ ساخت ادمین در پاسارگارد نامشخص است؛ پیش از تأیید دوباره، "
    "ادمین‌های پاسارگارد را بررسی کنید. تأیید دوباره پس از ۵ دقیقه ممکن است."
)


def application_id_of(order: Order) -> int | None:
    """The application a ``reseller_app:<id>`` order pays for."""
    note = (order.note or "").strip()
    if not note.startswith("reseller_app:"):
        return None
    raw_id = note.split(":", 1)[1]
    return int(raw_id) if raw_id.isdigit() else None


def _status_lines(app: ResellerApplication | None, error: str | None) -> list[str]:
    lines: list[str] = []
    if error:
        lines.append(kv_line("⚠️", "فعال‌سازی خودکار انجام نشد", html.escape(error)))
    if app is not None and app.status == ResellerApplicationStatus.PROVISIONING.value:
        lines.append(f"⏳ {OUTCOME_UNKNOWN_NOTE}")
    else:
        lines.append(f"🕓 {AWAITING_REVIEW_NOTE}")
    return lines


async def paid_application_admin_notice(
    session: AsyncSession,
    order: Order,
    *,
    approved: bool,
    error: str | None = None,
) -> str:
    """Telegram-HTML notice for staff after a reseller application's fee was paid."""
    app_id = application_id_of(order)
    app = await session.get(ResellerApplication, app_id) if app_id else None
    plan = await session.get(ResellerPlan, int(app.plan_id)) if app and app.plan_id else None
    user = await session.get(BotUser, int(order.user_id)) if order.user_id else None
    title = APPROVED_TITLE if approved else PENDING_TITLE
    lines = [
        f"<b>{title}</b>" + (f" #{app_id}" if app_id else ""),
        kv_line("🧾", "سفارش", f"#{order.id}"),
        kv_line("👤", "کاربر", format_user_label(user) if user else "—"),
        kv_line("📦", "پلن", html.escape((plan.name or "").strip() or "—") if plan else "—"),
        kv_line("💳", "نوع", reseller_billing_mode_label(reseller_plan_mode_of(plan))),
        kv_line("💰", "مبلغ", format_toman(int(order.amount or 0), get_settings().currency)),
    ]
    lines += [AUTO_APPROVED_NOTE] if approved else _status_lines(app, error)
    return info_block(lines)
