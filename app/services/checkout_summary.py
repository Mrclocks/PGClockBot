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
from app.services import checkout_texts as texts
from app.services.formatting import copyable, format_message, format_plan_duration_days, format_toman, info_block
from app.services.custom_service_name import preview_username
from app.services.cashback import quote_cashback
from app.services.db_safe import rollback_quiet
from app.services.discount_rules import rule_name_for_order
from app.services.orders import CUSTOM_ORDER_NOTE
from app.services.rich_text import custom_emoji_html, icon_heading_html, rich_plain_text, unpack_rich_text
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

_SERVICE_NOTES = ("renew:", "svc_addon:", "reseller_app:", "res_cap:", "res_pkg:")
_EACH_SERVICE = " هر سرویس"


def _setting_raw(ui: dict[str, str], key: str) -> str:
    """The shop's text for ``key`` (premium emoji packed in), or the built-in one when blank."""
    raw = ui.get(key) or ""
    return raw if rich_plain_text(raw).strip() else texts.CHECKOUT_TEXT_DEFAULTS[key]


def _row(ui: dict[str, str], key: str, value: str, *, label_suffix: str = "") -> str:
    """One invoice row: the editable label (icon outside the bold part), then ``value`` (HTML)."""
    return f"\u200f{icon_heading_html(_setting_raw(ui, key), suffix=f'{label_suffix}:')} {value}"


def _title(ui: dict[str, str], order: Order) -> str:
    key = texts.BULK_TITLE_KEY if int(order.quantity or 1) > 1 else texts.TITLE_KEY
    text, entities = unpack_rich_text(_setting_raw(ui, key))
    return custom_emoji_html(text, entities).strip().replace(texts.ORDER_ID_PLACEHOLDER, str(int(order.id)))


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
    lines = [_row(ui, texts.PLAN_KEY, f"<b>{html.escape(plan.name or 'پلن')}</b>")]
    if plan.description and not custom:
        lines.append(description_html(plan, limit=None))
    lines += [
        _row(ui, texts.DURATION_KEY, f"<b>{format_plan_duration_days(plan.duration_days)}</b>", label_suffix=each),
        _row(ui, texts.VOLUME_KEY, f"<b>{_volume(plan)}</b>", label_suffix=each),
    ]
    if quantity > 1:
        lines.append(_row(ui, texts.QUANTITY_KEY, f"<b>{quantity}</b>"))
    if not custom:
        # The plan's catalog price: crossed out with its deadline while a discount runs.
        quote = quote_price(product_target(plan), await active_discounts(session, shop_id=order.reseller_id))
        if quote.original_price is not None or quantity > 1:
            lines.append(_row(ui, texts.PRICE_KEY, price_html(quote, currency), label_suffix=each))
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
    return _row(ui or {}, texts.CASHBACK_KEY, f"<b>{format_toman(amount, currency)}</b> (بعد از تحویل، در کیف پول)")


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
    discount = (texts.AUTO_DISCOUNT_KEY, f" ({html.escape(rule_name)})") if rule_name else (texts.DISCOUNT_KEY, "")
    reductions = (
        (int(order.discount_amount or 0) - random_discount, discount),
        (random_discount, (texts.RANDOM_DISCOUNT_KEY, "")),
    )
    return [
        _row(ui, key, f"−{format_toman(amount, currency)}", label_suffix=suffix)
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
        lines.append(_row(ui, texts.SERVICE_NAME_KEY, copyable(username)))
    lines.extend(_discount_lines(order, currency, ui, rule_name=await _rule_name(session, order)))
    if notice:
        lines.append(notice)
    lines.append(_row(ui, texts.AMOUNT_KEY, f"<b>{format_toman(order.amount, currency)}</b>"))
    cashback = await _cashback_line(session, order, currency, ui)
    if cashback:
        lines.append(cashback)
    return format_message(_title(ui, order), info_block(lines))
