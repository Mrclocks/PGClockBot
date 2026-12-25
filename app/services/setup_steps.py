"""The «راه‌اندازی» card of the owner's home page: what is left before a customer can buy.

Every step is read from what the shop really has, never from a box somebody ticked. A paid order that was delivered
proves the bot, PasarGuard and a plan at once, so an old install whose bot is down for an hour gets the connection
warning, not a card that asks to set the bot up again. The card goes away with the last step, or when the owner hides it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, PaymentMethod, Plan
from app.services.db_safe import rollback_quiet
from app.services.finance_tabs import PAYMENT_SETTINGS_HREF
from app.services.inbox_dismissals import HOME_SETUP_KEY, load_dismissals
from app.services.payment_destinations import enabled_cards, enabled_crypto_wallets, enabled_gateways
from app.services.users import on

logger = logging.getLogger(__name__)

STEP_BOT = "bot"
STEP_PASARGUARD = "pg"
STEP_PAYMENT = "payment"
STEP_PLAN = "plan"
STEP_ORDER = "order"

CONNECTIONS_HREF = "/settings?tab=bot"
PLANS_HREF = "/plans"
ORDERS_HREF = "/finance?tab=orders"
# Methods that take money without one of the shop's own cards, links or wallets behind them.
_ONLINE_SWITCHES = ("pay_psp_enabled", "pay_bbc_enabled", "pay_cardpay_enabled")
_FREE_METHODS = (PaymentMethod.WALLET.value, PaymentMethod.STAFF_FREE.value, PaymentMethod.REWARD_GIFT.value)


@dataclass(frozen=True, slots=True)
class SetupStep:
    key: str
    label: str
    hint: str
    icon: str
    href: str
    done: bool


@dataclass(frozen=True, slots=True)
class SetupCard:
    steps: tuple[SetupStep, ...]

    @property
    def done(self) -> int:
        return sum(1 for step in self.steps if step.done)

    @property
    def open_keys(self) -> frozenset[str]:
        """Steps still open: a warning elsewhere on the page must not tell the same problem again."""
        return frozenset(step.key for step in self.steps if not step.done)


@dataclass(frozen=True, slots=True)
class ShopFacts:
    has_plan: bool
    has_delivered_order: bool
    has_paid_order: bool


async def _read_facts(session: AsyncSession) -> ShopFacts:
    delivered = (Order.reseller_id.is_(None), Order.status == OrderStatus.DELIVERED.value)
    plan = exists(select(Plan.id).where(Plan.owner_reseller_id.is_(None), Plan.is_active.is_(True)))
    order = exists(select(Order.id).where(*delivered))
    paid = exists(select(Order.id).where(*delivered, Order.payment_method.not_in(_FREE_METHODS)))
    row = (await session.execute(select(plan, order, paid))).one()
    return ShopFacts(*(bool(value) for value in row))


def _takes_payment(ui: Mapping[str, str]) -> bool:
    settings = dict(ui)
    if on(settings.get("pay_card_enabled", "1")) and enabled_cards(settings):
        return True
    if on(settings.get("pay_gateway_enabled")) and enabled_gateways(settings):
        return True
    if on(settings.get("pay_crypto_enabled")) and enabled_crypto_wallets(settings):
        return True
    return any(on(settings.get(key)) for key in _ONLINE_SWITCHES)


def _connection(state: Mapping[str, Any], waiting: str) -> tuple[bool, str]:
    """Whether a link is up, and what to say while it is not. A link that did not answer in time is not called broken."""
    if state.get("ok"):
        return True, ""
    if state.get("unchecked"):
        return False, "هنوز بررسی نشده است."
    return False, str(state.get("error") or waiting)


def build_setup_card(
    facts: ShopFacts, ui: Mapping[str, str], *, bot: Mapping[str, Any], pg: Mapping[str, Any]
) -> SetupCard | None:
    """The card for this state of the shop, or None when nothing is left to do."""
    bot_up, bot_hint = _connection(bot, "توکن ربات را از BotFather بگیرید.")
    pg_up, pg_hint = _connection(pg, "نشانی و حساب پاسارگارد را وارد کنید.")
    works = facts.has_delivered_order
    username = str(bot.get("username") or "").lstrip("@")
    steps = (
        SetupStep(STEP_BOT, "ربات تلگرام", bot_hint, "bot", CONNECTIONS_HREF, bot_up or works),
        SetupStep(STEP_PASARGUARD, "پاسارگارد", pg_hint, "nodes", CONNECTIONS_HREF, pg_up or works),
        SetupStep(STEP_PAYMENT, "کارت بانکی", "کارتی که مشتری به آن پول می‌ریزد.", "card", PAYMENT_SETTINGS_HREF,
                  facts.has_paid_order or _takes_payment(ui)),
        SetupStep(STEP_PLAN, "اولین پلن", "حجم، مدت و قیمت چیزی که می‌فروشید.", "plans", PLANS_HREF,
                  facts.has_plan or works),
        SetupStep(STEP_ORDER, "خرید آزمایشی", "یک بار از ربات خودتان بخرید و تحویل بگیرید.", "cart",
                  f"https://t.me/{username}" if username else ORDERS_HREF, works),
    )
    card = SetupCard(steps)
    return card if card.open_keys else None


async def load_setup_card(
    session: AsyncSession, staff: dict, ui: Mapping[str, str], *, bot: Mapping[str, Any], pg: Mapping[str, Any]
) -> SetupCard | None:
    """The owner's card, or None when it is complete, hidden or could not be read: a helper never breaks the page."""
    if not ui:
        return None
    try:
        card = build_setup_card(await _read_facts(session), ui, bot=bot, pg=pg)
        if card is None:
            return None
        hidden = any(row.alert_key == HOME_SETUP_KEY for row in await load_dismissals(session, staff))
        return None if hidden else card
    except Exception:
        logger.exception("home setup card failed")
        await rollback_quiet(session)
        return None
