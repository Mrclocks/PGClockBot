"""What the customer is paying for, shown above the payment methods of a new purchase.

The bot used to show these details on a separate confirm screen before the order was
created. That screen is gone, so the payment screen carries them instead, and every way
back to it (a discount code, a cancelled input) shows the same summary.
"""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, Plan
from app.services.catalog_descriptions import description_html
from app.services.catalog_pricing import active_discounts, price_html, product_target, quote_price
from app.services.bot_text_render import label_row, text_html
from app.services.formatting import copyable, format_message, format_plan_duration_days, format_toman, info_block
from app.services.custom_service_name import preview_username
from app.services.cashback import quote_cashback
from app.services.db_safe import rollback_quiet
from app.services.discount_rules import rule_name_for_order
from app.services.orders import CUSTOM_ORDER_NOTE
from app.services.plan_hwid import plan_device_label
from app.services.plan_start import customer_start_label
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

_SERVICE_NOTES = ("renew:", "svc_addon:", "reseller_app:", "res_cap:", "res_pkg:")
_EACH_SERVICE = " هر سرویس"


def _title(ui: dict[str, str], order: Order) -> str:
    key = "checkout_title_bulk" if int(order.quantity or 1) > 1 else "checkout_title"
    return text_html(ui, key, order_id=int(order.id))


def _is_new_purchase(order: Order) -> bool:
    note = (order.note or "").strip()
    return not note.startswith(_SERVICE_NOTES)


def _volume(plan: Plan) -> str:
    return f"{plan.data_limit_gb:g} گیگابایت" if plan.data_limit_gb else "نامحدود"


async def _plan_lines(
    session: AsyncSession, plan: Plan, order: Order, currency: str, ui: dict[str, str]
) -> list[str]:
    custom = (order.note or "").strip() == CUSTOM_ORDER_NOTE
    quantity = int(order.quantity or 1)
    each = _EACH_SERVICE if quantity > 1 else ""
    lines = [label_row(ui, "checkout_label_plan", f"<b>{html.escape(plan.name or 'پلن')}</b>")]
    if plan.description and not custom:
        lines.append(description_html(plan, limit=None))
    lines += [
        label_row(ui, "checkout_label_duration", f"<b>{format_plan_duration_days(plan.duration_days)}</b>", suffix=each),
        label_row(ui, "checkout_label_volume", f"<b>{_volume(plan)}</b>", suffix=each),
    ]
    devices = plan_device_label(plan)
    if devices:
        lines.append(label_row(ui, "checkout_label_devices", f"<b>{devices}</b>", suffix=each))
    start = customer_start_label(plan)
    if start:
        lines.append(label_row(ui, "checkout_label_start", f"<b>{start}</b>"))
    if quantity > 1:
        lines.append(label_row(ui, "checkout_label_quantity", f"<b>{quantity}</b>"))
    if not custom:
        # The plan's catalog price: crossed out with its deadline while a discount runs.
        quote = quote_price(product_target(plan), await active_discounts(session, shop_id=order.reseller_id))
        if quote.original_price is not None or quantity > 1:
            lines.append(label_row(ui, "checkout_label_price", price_html(quote, currency), suffix=each))
    return lines


async def _cashback_line(
    session: AsyncSession, order: Order, currency: str, ui: dict[str, str] | None = None
) -> str | None:
    """«کش‌بک این خرید» from the same rules that grant it; a failure never hides the checkout."""
    try:
        _rule_id, amount = await quote_cashback(session, order, at=datetime.now(timezone.utc))
    except SQLAlchemyError:
        logger.warning("cashback preview failed order=%s", order.id, exc_info=True)
        await rollback_quiet(session)
        return None
    if amount <= 0:
        return None
    return label_row(ui or {}, "checkout_label_cashback", f"<b>{format_toman(amount, currency)}</b> (بعد از تحویل، در کیف پول)")


async def _rule_name(session: AsyncSession, order: Order) -> str | None:
    """Name of the automatic rule behind the order's discount; a failure falls back to «تخفیف»."""
    try:
        return await rule_name_for_order(session, order)
    except SQLAlchemyError:
        logger.warning("discount rule lookup failed order=%s", order.id, exc_info=True)
        await rollback_quiet(session)
        return None


def _discount_lines(order: Order, currency: str, ui: dict[str, str], *, rule_name: str | None = None) -> list[str]:
    random_discount = int(order.random_discount_amount or 0)
    discount = ("checkout_label_auto_discount", f" ({html.escape(rule_name)})") if rule_name else ("checkout_label_discount", "")
    reductions = (
        (int(order.discount_amount or 0) - random_discount, discount),
        (random_discount, ("checkout_label_random_discount", "")),
    )
    return [
        label_row(ui, key, f"−{format_toman(amount, currency)}", suffix=suffix)
        for amount, (key, suffix) in reductions if amount > 0
    ]


async def checkout_summary(
    session: AsyncSession, order: Order, *, currency: str, notice: str | None = None
) -> str:
    """HTML summary of ``order`` for the payment screen.

    ``notice`` is an already-escaped line such as «تخفیف اعمال شد ✅». Renewals, add-ons
    and reseller applications keep their own context and get the order id and amount only.
    """
    # The order's own shop, never the bot it is shown in; 0 pins the platform's texts.
    ui = await get_all_settings(session, reseller_id=int(order.reseller_id) if order.reseller_id else 0)
    plan = await session.get(Plan, int(order.plan_id)) if order.plan_id else None
    new_purchase = plan is not None and _is_new_purchase(order)
    lines = await _plan_lines(session, plan, order, currency, ui) if new_purchase else []
    if order.requested_username:
        username = await preview_username(session, order, order.requested_username)
        lines.append(label_row(ui, "checkout_label_service_name", copyable(username)))
    lines.extend(_discount_lines(order, currency, ui, rule_name=await _rule_name(session, order)))
    if notice:
        lines.append(notice)
    lines.append(label_row(ui, "checkout_label_amount", f"<b>{format_toman(order.amount, currency)}</b>"))
    cashback = await _cashback_line(session, order, currency, ui)
    if cashback:
        lines.append(cashback)
    return format_message(_title(ui, order), info_block(lines))
