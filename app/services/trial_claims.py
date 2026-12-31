"""The claim that makes a free trial a one-time thing: taking it, giving it back, and who may take one.

Every place that sells a trial (bot, Mini App) goes through ``claim_trial`` when the order is made, so a
button that is still on an old screen cannot pass a rule the current menu already applies.
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import delete, exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import BotUser, Order, Plan, TrialClaim, UserService
from app.services.purchase_contact import verified_contact_phone_hash
from app.services.service_scope import shop_services_clause
from app.services.trial_guard import assert_trial_account_age
from app.services.users import on

# On: a customer who already owns a service in the shop may still take its one trial.
TRIAL_SERVICE_OWNERS_KEY = "trial_for_service_owners"
REQUIRE_CONTACT_KEY = "trial_require_contact"
REQUIRE_IRAN_PHONE_KEY = "trial_require_iran_phone"

ALREADY_TAKEN = "پلن تست رایگان را قبلاً دریافت کرده‌اید"
OWNS_SERVICE = "تست رایگان فقط برای کاربری است که در این فروشگاه سرویسی ندارد"
CONTACT_NEEDED = "برای این تست باید شماره تماس خود را تأیید کنید؛ تست را از داخل ربات بگیرید"
CLAIM_GONE = "نوبت این سفارش تست آزاد شده است؛ مشتری باید تست را دوباره از فروشگاه بگیرد"


def trial_shop_key(shop_id: int | None) -> str:
    """The ``TrialClaim.shop_key`` of a shop (``None`` = the platform)."""
    return "platform" if shop_id is None else str(int(shop_id))


def trial_needs_contact(settings: Mapping[str, str]) -> bool:
    """The Iran-only rule can only be checked on a shared number, so it asks for one by itself."""
    return on(settings.get(REQUIRE_CONTACT_KEY)) or on(settings.get(REQUIRE_IRAN_PHONE_KEY))


def trial_open_to_service_owners(settings: Mapping[str, str] | None) -> bool:
    return on((settings or {}).get(TRIAL_SERVICE_OWNERS_KEY))


def _is_trial_service() -> ColumnElement[bool]:
    return exists(select(Plan.id).where(Plan.id == UserService.plan_id, Plan.is_trial.is_(True)))


async def owns_service_besides_trial(session: AsyncSession, user_id: int, shop_id: int | None) -> bool:
    """A service of this shop other than an earlier trial, listed or already gone from the panel."""
    found = await session.scalar(
        select(UserService.id)
        .where(UserService.bot_user_id == int(user_id), shop_services_clause(shop_id), ~_is_trial_service())
        .limit(1)
    )
    return found is not None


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


async def claim_trial(
    session: AsyncSession, *, user_id: int, shop_id: int | None, settings: Mapping[str, str],
    phone_hash: str | None = None,
) -> TrialClaim:
    """Take the customer's trial of this shop, or raise ``ValueError`` with the reason to show.

    Nothing is committed: the caller links the claim to its order in the same transaction.
    """
    phone_hash = await _claim_phone_hash(session, user_id, settings=settings, shared_hash=phone_hash)
    await assert_trial_account_age(session, user_id, settings=settings)
    if not trial_open_to_service_owners(settings) and await owns_service_besides_trial(session, user_id, shop_id):
        raise ValueError(OWNS_SERVICE)
    claim = TrialClaim(
        user_id=int(user_id),
        shop_key=trial_shop_key(shop_id),
        phone_hash=phone_hash,
        telegram_id=await session.scalar(select(BotUser.telegram_id).where(BotUser.id == int(user_id))),
    )
    try:
        # The unique keys close the race between two taps and between accounts sharing a number.
        async with session.begin_nested():
            session.add(claim)
            await session.flush()
    except IntegrityError as exc:
        raise ValueError(ALREADY_TAKEN) from exc
    return claim


async def release_trial_claim(session: AsyncSession, order: Order) -> None:
    """Give the trial of this undelivered order back; nothing is committed.

    Only the claim this order took: one without an order (its order was deleted, or it came from an
    old bot) belongs to a trial that was used, whatever else the customer cancels.
    """
    await session.execute(
        delete(TrialClaim).where(TrialClaim.order_id == int(order.id)).execution_options(synchronize_session=False)
    )


async def assert_trial_claim_held(session: AsyncSession, order: Order) -> None:
    """Refuse to deliver a trial order whose claim was given back: the customer may hold another trial."""
    if not await is_trial_order(session, order):
        return
    held = await session.scalar(select(TrialClaim.id).where(TrialClaim.order_id == int(order.id)))
    if held is None:
        raise ValueError(CLAIM_GONE)
