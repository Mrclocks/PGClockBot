"""Taking a free trial and giving it back.

Every place that sells a trial (bot, Mini App) goes through ``claim_trial`` when the order is made, so a
button that is still on an old screen cannot pass a rule the current menu already applies.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, Plan, TrialClaim
from app.services.purchase_contact import verified_contact_phone_hash
from app.services.trial_guard import assert_trial_account_age
from app.services.trial_quota import (
    ALREADY_TAKEN,
    is_shop_customer,
    quota_left_clause,
    trial_allowance,
    trial_rules,
    trial_shop_key,
)
from app.services.users import on

REQUIRE_CONTACT_KEY = "trial_require_contact"
REQUIRE_IRAN_PHONE_KEY = "trial_require_iran_phone"

NOT_FOR_CUSTOMERS = "تست رایگان فقط برای کاربری است که در این فروشگاه سرویسی ندارد و خریدی نکرده است"
CONTACT_NEEDED = "برای این تست باید شماره تماس خود را تأیید کنید؛ تست را از داخل ربات بگیرید"
CLAIM_GONE = "نوبت این سفارش تست آزاد شده است؛ مشتری باید تست را دوباره از فروشگاه بگیرد"


def trial_needs_contact(settings: Mapping[str, str]) -> bool:
    """The Iran-only rule can only be checked on a shared number, so it asks for one by itself."""
    return on(settings.get(REQUIRE_CONTACT_KEY)) or on(settings.get(REQUIRE_IRAN_PHONE_KEY))


async def is_trial_order(session: AsyncSession, order: Order) -> bool:
    if order.plan_id is None:
        return False
    return bool(await session.scalar(select(Plan.is_trial).where(Plan.id == int(order.plan_id))))


async def _claim_phone_hash(
    session: AsyncSession, user_id: int, *, settings: Mapping[str, str], shared_hash: str | None
) -> str | None:
    """The number this trial is tied to; raises when the shop needs one and there is none to use."""
    phone_hash = (shared_hash or "").strip() or None
    if phone_hash or not trial_needs_contact(settings):
        return phone_hash
    if not on(settings.get(REQUIRE_IRAN_PHONE_KEY)):
        # A number verified for purchases is the same proof. The Iran-only rule cannot reuse it:
        # the stored hash does not say which country the number is from.
        phone_hash = await verified_contact_phone_hash(session, int(user_id))
    if not phone_hash:
        raise ValueError(CONTACT_NEEDED)
    return phone_hash


async def _assert_phone_free(session: AsyncSession, *, user_id: int, shop_key: str, phone_hash: str | None) -> None:
    """Another account that took a trial with this number uses it up for everyone."""
    if phone_hash is None:
        return
    taken = await session.scalar(
        select(TrialClaim.id).where(
            TrialClaim.shop_key == shop_key, TrialClaim.phone_hash == phone_hash, TrialClaim.user_id != int(user_id)
        )
    )
    if taken is not None:
        raise ValueError(ALREADY_TAKEN)


async def claim_trial(
    session: AsyncSession, *, user_id: int, shop_id: int | None, settings: Mapping[str, str],
    phone_hash: str | None = None, now: datetime | None = None,
) -> TrialClaim:
    """Take one of the customer's trials of this shop, or raise ``ValueError`` with the reason to show.

    Nothing is committed: the caller links the claim to its order in the same transaction.
    """
    now = now or datetime.now(timezone.utc)
    rules = trial_rules(settings)
    shop_key = trial_shop_key(shop_id)
    phone_hash = await _claim_phone_hash(session, user_id, settings=settings, shared_hash=phone_hash)
    await assert_trial_account_age(session, user_id, settings=settings)
    if not rules.is_open_to_customers and await is_shop_customer(session, user_id, shop_id):
        raise ValueError(NOT_FOR_CUSTOMERS)
    await _assert_phone_free(session, user_id=user_id, shop_key=shop_key, phone_hash=phone_hash)
    refusal = (await trial_allowance(session, user_id=user_id, shop_id=shop_id, settings=settings, now=now)).refusal
    if refusal:
        raise ValueError(refusal)
    telegram_id = await session.scalar(select(BotUser.telegram_id).where(BotUser.id == int(user_id)))
    try:
        async with session.begin_nested():
            # The count and the wait are checked again by the update itself, so of two taps one wins.
            again = await session.scalar(
                update(TrialClaim)
                .where(
                    TrialClaim.user_id == int(user_id), TrialClaim.shop_key == shop_key, quota_left_clause(rules, now)
                )
                .values(
                    used_count=TrialClaim.used_count + 1,
                    last_claimed_at=now,
                    order_id=None,
                    # The first number stays: replacing it would free it for another account.
                    phone_hash=func.coalesce(TrialClaim.phone_hash, phone_hash),
                    telegram_id=func.coalesce(TrialClaim.telegram_id, telegram_id),
                )
                .returning(TrialClaim)
                .execution_options(synchronize_session=False, populate_existing=True)
            )
            if again is not None:
                return again
            claim = TrialClaim(
                user_id=int(user_id), shop_key=shop_key, phone_hash=phone_hash, telegram_id=telegram_id,
                used_count=1, created_at=now, last_claimed_at=now,
            )
            session.add(claim)
            await session.flush()
            return claim
    except IntegrityError as exc:
        # A second tap, or another account with the same number, took it first.
        raise ValueError(ALREADY_TAKEN) from exc


async def release_trial_claim(session: AsyncSession, order: Order) -> None:
    """Give the trial of this undelivered order back; nothing is committed.

    Only the claim this order took: one without an order (its order was deleted, or it came from an
    old bot) belongs to a trial that was used, whatever else the customer cancels.
    """
    mine = TrialClaim.order_id == int(order.id)
    # The order made this row (both times are set together only then), so nothing older is lost with it.
    await session.execute(
        delete(TrialClaim)
        .where(mine, TrialClaim.used_count <= 1, TrialClaim.last_claimed_at == TrialClaim.created_at)
        .execution_options(synchronize_session=False)
    )
    # The customer had waited long enough for this trial, so nothing is left to wait for.
    await session.execute(
        update(TrialClaim)
        .where(mine)
        .values(used_count=func.greatest(TrialClaim.used_count - 1, 0), last_claimed_at=None, order_id=None)
        .execution_options(synchronize_session=False)
    )


async def assert_trial_claim_held(session: AsyncSession, order: Order) -> None:
    """Refuse to deliver a trial order whose claim was given back: the customer may hold another trial."""
    if not await is_trial_order(session, order):
        return
    held = await session.scalar(select(TrialClaim.id).where(TrialClaim.order_id == int(order.id)))
    if held is None:
        raise ValueError(CLAIM_GONE)
