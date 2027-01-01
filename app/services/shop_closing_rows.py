"""Which shop-keyed rows follow a closed shop's customers, and moving them.

Every table that names a shop has its fate written here; a test fails when a new one has none, so a
later feature cannot leave a customer's things behind in a shop that no longer exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import models as m
from app.services.deposit_ledger import move_deposits
from app.services.wallet import credit_wallet, debit_wallet

WALLET_BATCH = 200
# Nobody paid these yet; a receipt or a gateway payment on its way stops the closing before they are dropped.
# A refused order may be paid again and keeps its chosen service name reserved, so it ends too.
# Paid and not finished: whoever delivers them has the shop and the customer in hand.
ORDERS_ON_THEIR_WAY = ("paid", "delivering")
UNPAID_ORDERS = ("pending", "awaiting_receipt", "awaiting_approval", "rejected")

# The customer's own things: the shop that takes the customer over goes on with them.
FOLLOWS_CUSTOMER: dict[str, tuple[type[Any], str]] = {
    model.__tablename__: (model, column)
    for model, column in (
        (m.UserService, "shop_id"),
        (m.Order, "reseller_id"),
        (m.Payment, "wallet_shop_id"),
        (m.PaymentVoid, "shop_id"),
        (m.Ticket, "reseller_id"),
        (m.ServiceAutomation, "shop_id"),
        (m.ServiceReservation, "shop_id"),
        (m.ServiceFreeze, "shop_id"),
        (m.ServiceHold, "shop_id"),
        (m.ServiceEmergency, "shop_id"),
        (m.ServiceCancellation, "reseller_id"),
        (m.ServiceTransfer, "shop_id"),
        (m.ServiceLinkReset, "shop_id"),
        (m.ServiceImportRequest, "shop_id"),
        (m.DeliveryFailure, "reseller_id"),
        (m.CustomerNotice, "shop_id"),
        # Money or volume already earned and not paid out yet, and what a later refund takes back.
        (m.CashbackGrant, "shop_id"),
        (m.ReferralReward, "shop_id"),
        (m.RewardGrant, "shop_id"),
    )
}

# Moved by a rule of their own in this module.
MOVED_BY_RULE = frozenset({"bot_users", "bot_user_shops", "deposit_records", "shop_wallets", "plans"})

# Removed or detached with the representative itself (``resellers.revoke_reseller``).
ENDS_WITH_REPRESENTATIVE = frozenset({
    "reseller_profiles", "org_principals", "org_principal_provisions", "org_principal_web_identities",
    "pg_admin_subscriptions", "pg_staff_access", "pg_admin_creations", "pg_admin_owner_accounts",
})

# The closed shop's own catalogue, settings, books and history. They keep naming it: nobody else may sell
# from them, and the owner still reads them when settling with the representative.
STAYS_WITH_SHOP = frozenset({
    "account_holds", "assistant_actions", "assistant_messages", "assistant_models", "assistant_usage",
    "broadcast_logs", "broadcast_unreachable", "cashback_budgets", "cashback_rules", "catalog_discounts",
    "channel_post_drafts", "channel_posts", "charge_codes", "child_packages", "child_price_plans", "connection_monitor_snapshots",
    "connection_monitor_states", "connection_monitor_targets", "coupon_programs", "credit_events",
    "credit_statements", "customer_trust_events", "discount_budgets", "discount_rules", "entry_approvals",
    "faq_items", "funnel_events", "loyalty_discount_entitlements", "loyalty_rewards", "lucky_wheel_prizes",
    "lucky_wheel_spins", "lucky_wheel_user_state", "marketing_preferences", "message_button_presets",
    "message_text_presets",
    "order_discounts", "outage_incidents", "outage_reports", "owner_telegram_links", "package_changes", "panel_tickets",
    "payg_panel_snapshots", "payment_settlements", "pg_bulk_jobs", "plan_categories", "points_rules",
    "points_transactions", "purchase_contacts", "random_discount_draws", "random_discount_reservations",
    "random_discounts", "receipt_reject_reasons", "receipt_verifiers", "reseller_billing_rates", "reseller_billing_transactions",
    "reseller_applications", "reseller_charges", "reseller_settings", "service_addon_packs", "service_import_offer_dismissals",
    "shop_broad_campaign_days", "shop_channels", "shop_credit_accounts", "shop_payg_prices", "shop_points", "shop_points_adjust_days",
    "shop_rate_notices",
    "shop_staff_actions", "shop_targeted_message_days", "shop_wallet_adjust_days", "switch_reverts",
    "targeted_campaigns", "terms_acceptances", "ticket_canned_replies", "ticket_categories", "trial_claims",
    "usage_rate_marks", "volume_holds", "wallet_transactions",
})


@dataclass(slots=True)
class MovedMoney:
    """What the closed shop owed its customers and the new shop owes them from now on."""

    customers: int = 0
    amount: int = 0


async def _move_members(session: AsyncSession, shop_id: int, to_shop: int | None) -> None:
    """Everybody the shop knew is a customer of the new shop, seen first when the old shop saw them."""
    known = m.BotUserShop
    if to_shop is None:
        unique: dict[str, Any] = {"index_elements": ["bot_user_id"], "index_where": known.shop_id.is_(None)}
    else:
        unique = {"index_elements": ["bot_user_id", "shop_id"], "index_where": known.shop_id.is_not(None)}
    people = select(known.bot_user_id, func.cast(to_shop, known.shop_id.type), known.created_at).where(
        known.shop_id == shop_id, known.bot_user_id != (to_shop or 0)
    )
    await session.execute(
        insert(known).from_select(["bot_user_id", "shop_id", "created_at"], people).on_conflict_do_nothing(**unique)
    )
    await session.execute(
        update(m.BotUser).where(m.BotUser.reseller_id == shop_id, m.BotUser.id != (to_shop or 0))
        .values(reseller_id=to_shop).execution_options(synchronize_session="fetch")
    )


async def move_rows(session: AsyncSession, shop_id: int, to_shop: int | None) -> int:
    """Hand the customers and their things to ``to_shop`` (None = the main shop); the caller commits.

    Automatic purchases are switched off: they would buy the closed shop's plans at its prices.
    Returns how many services moved.
    """
    await session.execute(
        update(m.ServiceAutomation).where(m.ServiceAutomation.shop_id == shop_id)
        .values(renew_enabled=False, duration_enabled=False, volume_enabled=False)
        .execution_options(synchronize_session=False)
    )
    moved_services = 0
    for model, column in FOLLOWS_CUSTOMER.values():
        shop = getattr(model, column)
        done = await session.execute(
            update(model).where(shop == shop_id).values({column: to_shop}).execution_options(synchronize_session=False)
        )
        if model is m.UserService:
            moved_services = int(done.rowcount or 0)
    await _move_members(session, shop_id, to_shop)
    await move_deposits(session, shop_id, to_shop)
    await session.execute(
        update(m.Plan).where(m.Plan.owner_reseller_id == shop_id).values(category_id=None, is_active=False)
        .execution_options(synchronize_session=False)
    )
    return moved_services


async def move_wallets(session: AsyncSession, shop_id: int, to_shop: int | None, *, reason: str) -> MovedMoney:
    """Every customer's balance in the closed shop becomes their balance in the new one.

    One commit per customer holds both sides, so a stop in between never makes or loses money and a second
    run only finds the balances that are still there.
    """
    moved, purse = MovedMoney(), m.ShopWallet
    while True:
        rows = (await session.execute(
            select(purse.user_id, purse.balance).where(purse.reseller_id == shop_id, purse.balance > 0)
            .order_by(purse.id).limit(WALLET_BATCH)
        )).all()
        if not rows:
            return moved
        for user_id, balance in rows:
            user = await session.get(m.BotUser, int(user_id))
            await debit_wallet(session, user, int(balance), reason, shop_id=shop_id, commit=False)
            await credit_wallet(session, user, int(balance), reason, shop_id=to_shop, commit=False)
            await session.commit()
            moved.customers += 1
            moved.amount += int(balance)


def payment_on_its_way() -> Any:
    """A payment somebody still answers: its receipt was sent, or a gateway may confirm it any moment."""
    paying = select(m.PaymentSettlement.payment_id).where(
        m.PaymentSettlement.status.in_(("created", "awaiting", "settling")),
        or_(
            m.PaymentSettlement.status == "settling",
            m.PaymentSettlement.created_at > func.now() - func.make_interval(0, 0, 0, 0, 1),
        ),
    )
    return and_(
        m.Payment.status == "pending",
        or_(m.Payment.receipt_at.is_not(None), m.Payment.receipt_file_id.is_not(None), m.Payment.id.in_(paying)),
    )


async def open_work(session: AsyncSession, shop_id: int) -> tuple[int, int]:
    """(receipts or gateway payments on their way, paid orders not delivered) that belong to this shop."""
    payments = await session.scalar(
        select(func.count()).select_from(m.Payment).outerjoin(m.Order, m.Order.id == m.Payment.order_id).where(
            payment_on_its_way(), or_(m.Payment.wallet_shop_id == shop_id, m.Order.reseller_id == shop_id),
        )
    )
    orders = await session.scalar(
        select(func.count()).select_from(m.Order)
        .where(m.Order.reseller_id == shop_id, m.Order.status.in_(ORDERS_ON_THEIR_WAY))
    )
    return int(payments or 0), int(orders or 0)


async def waiting_applications(session: AsyncSession, shop_id: int) -> int:
    """Requests to this shop, or its own request for its next period, that somebody must still decide."""
    app = m.ResellerApplication
    return int(await session.scalar(
        select(func.count()).select_from(app).where(
            app.shop_id.is_not(None), or_(app.shop_id == shop_id, app.user_id == shop_id),
            app.status.in_(("awaiting_approval", "provisioning")),
        )
    ) or 0)


async def drop_unpaid(session: AsyncSession, shop_id: int) -> None:
    """Orders and top-ups nobody paid: their price and their card were the closed shop's; the caller commits."""
    unpaid = select(m.Order.id).where(m.Order.reseller_id == shop_id, m.Order.status.in_(UNPAID_ORDERS))
    await session.execute(
        update(m.Payment)
        .where(m.Payment.status == "pending", or_(m.Payment.wallet_shop_id == shop_id, m.Payment.order_id.in_(unpaid)))
        .values(status="rejected", review_note="shop closed").execution_options(synchronize_session=False)
    )
    await session.execute(
        update(m.Order).where(m.Order.reseller_id == shop_id, m.Order.status.in_(UNPAID_ORDERS))
        .values(status="cancelled").execution_options(synchronize_session=False)
    )
