"""Bind a shop owner's real Telegram account to a shop that was granted to an existing PasarGuard admin.

Granting a shop to an existing PasarGuard admin creates its owner account with an internal, negative
Telegram id (``resellers._synthetic_telegram_id``), so the real person could never use the main bot as
that shop's owner. The platform owner issues a one-time link here; whoever opens it in the main bot
within ``LINK_TTL`` becomes the shop owner's Telegram account.

The shop id is the owner's ``bot_users.id`` and many tables point at it, so the shop never moves: the
owner row only takes the opener's Telegram id. The opener usually already has an account of their own
(the bot creates one on ``/start``). That account is never deleted or merged: when it holds nothing
(no service, order, payment, money, points, referral or special role) it is kept as a retired row with
a negative Telegram id; otherwise the link is refused and nothing changes.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    BotUser,
    Order,
    OwnerTelegramLink,
    Payment,
    PointsTransaction,
    ResellerApplication,
    ResellerProfile,
    Role,
    ShopPoints,
    ShopWallet,
    UserService,
    WalletTransaction,
)
from app.services.db_safe import rollback_quiet
from app.services.platform_identity import is_synthetic_telegram_id

logger = logging.getLogger(__name__)

START_PREFIX = "olink_"
TOKEN_BYTES = 18
TOKEN_LENGTH = 24
# Telegram start parameters: at most 64 characters of A-Z a-z 0-9 _ -.
START_PATTERN = rf"^{START_PREFIX}[A-Za-z0-9_-]{{{TOKEN_LENGTH}}}$"
LINK_TTL = timedelta(minutes=15)
PURGE_LIMIT = 500
# Retired accounts get ``RETIRED_TELEGRAM_ID_BASE - bot_users.id``: unique, negative, and outside the
# range of the internal ids given to shops of existing PasarGuard admins (around -2.1e15).
RETIRED_TELEGRAM_ID_BASE = -3_000_000_000_000_000
TELEGRAM_ID_MAX = 2**63 - 1

ALREADY_LINKED = "این نماینده از قبل به یک حساب تلگرام وصل است؛ لینک اتصال لازم نیست."
SHOP_NOT_FOUND = "نماینده یافت نشد."
LINK_EXPIRED = "این لینک اتصال منقضی شده، قبلاً استفاده شده یا معتبر نیست. از مدیر لینک تازه بگیرید."
MAIN_BOT_ONLY = "لینک اتصال حساب نماینده فقط در ربات اصلی کار می‌کند."
ACCOUNT_HAS_ROLE = (
    "این حساب تلگرام خودش ادمین یا نماینده است و نمی‌تواند به این فروشگاه وصل شود. "
    "با حساب تلگرام دیگری لینک را باز کنید یا با مدیر تماس بگیرید."
)
ACCOUNT_HAS_HISTORY = (
    "این حساب تلگرام در ربات سابقه دارد (خرید، سرویس، کیف پول، امتیاز یا زیرمجموعه) "
    "و برای حفظ اطلاعاتش به‌طور خودکار وصل نمی‌شود. با مدیر تماس بگیرید."
)
ACCOUNT_BLOCKED = "این حساب تلگرام در ربات مسدود است و نمی‌تواند وصل شود. با مدیر تماس بگیرید."
TRY_AGAIN = "اتصال انجام نشد؛ چند ثانیه بعد دوباره لینک را باز کنید."
LINKED_TEXT = (
    "✅ حساب تلگرام شما به فروشگاه «{shop}» وصل شد.\n"
    "از این پس با همین حساب در ربات اصلی، نمایندگی و خرید بستهٔ ترافیکی را می‌بینید. /start را بزنید."
)


class OwnerLinkError(ValueError):
    """An expected refusal; its message is a fixed Persian text that is safe to show."""


@dataclass(frozen=True, slots=True)
class IssuedLink:
    token: str
    expires_at: datetime

    @property
    def start_payload(self) -> str:
        return f"{START_PREFIX}{self.token}"


@dataclass(frozen=True, slots=True)
class LinkedOwner:
    shop_id: int
    shop_label: str
    retired_user_id: int | None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def needs_owner_link(owner: BotUser | None) -> bool:
    """True when a shop owner still sits on an internal id and has no real Telegram account."""
    return owner is not None and is_synthetic_telegram_id(owner.telegram_id)


def retired_telegram_id(user_id: int) -> int:
    return RETIRED_TELEGRAM_ID_BASE - int(user_id)


async def _purge_expired(session: AsyncSession, now: datetime) -> None:
    expired = select(OwnerTelegramLink.id).where(OwnerTelegramLink.expires_at <= now).limit(PURGE_LIMIT)
    await session.execute(delete(OwnerTelegramLink).where(OwnerTelegramLink.id.in_(expired)))


async def issue_owner_link(session: AsyncSession, *, shop_id: int, now: datetime | None = None) -> IssuedLink:
    """Mint a fresh link for ``shop_id``; any earlier link of that shop stops working."""
    now = now or datetime.now(timezone.utc)
    profile_id = await session.scalar(select(ResellerProfile.id).where(ResellerProfile.user_id == int(shop_id)))
    owner = await session.get(BotUser, int(shop_id))
    if profile_id is None or owner is None:
        raise OwnerLinkError(SHOP_NOT_FOUND)
    if not needs_owner_link(owner):
        raise OwnerLinkError(ALREADY_LINKED)
    await _purge_expired(session, now)
    await session.execute(delete(OwnerTelegramLink).where(OwnerTelegramLink.shop_id == int(shop_id)))
    token = secrets.token_urlsafe(TOKEN_BYTES)[:TOKEN_LENGTH]
    expires_at = now + LINK_TTL
    session.add(OwnerTelegramLink(shop_id=int(shop_id), token_hash=hash_token(token), expires_at=expires_at))
    await session.commit()
    logger.info("owner telegram link issued shop=%s", shop_id)
    return IssuedLink(token=token, expires_at=expires_at)


async def _claim_link(session: AsyncSession, token: str, now: datetime) -> int:
    """Delete the live link row for ``token`` and return its shop; the row lock makes a second claim miss."""
    if len(token) != TOKEN_LENGTH:
        raise OwnerLinkError(LINK_EXPIRED)
    shop_id = await session.scalar(
        delete(OwnerTelegramLink)
        .where(OwnerTelegramLink.token_hash == hash_token(token), OwnerTelegramLink.expires_at > now)
        .returning(OwnerTelegramLink.shop_id)
    )
    if shop_id is None:
        raise OwnerLinkError(LINK_EXPIRED)
    return int(shop_id)


async def _has_any(session: AsyncSession, column, user_id: int) -> bool:
    return await session.scalar(select(column).where(column == user_id).limit(1)) is not None


async def _has_history(session: AsyncSession, user: BotUser) -> bool:
    """True when the account owns anything a retired row would hide from its person."""
    if int(user.wallet_balance or 0) != 0 or int(user.points_balance or 0) != 0:
        return True
    user_id = int(user.id)
    owned = (
        UserService.bot_user_id,
        Order.user_id,
        Payment.user_id,
        WalletTransaction.user_id,
        PointsTransaction.user_id,
        ResellerApplication.user_id,
        BotUser.referred_by_id,
    )
    for column in owned:
        if await _has_any(session, column, user_id):
            return True
    for balance_model in (ShopWallet, ShopPoints):
        nonzero = await session.scalar(
            select(func.count()).select_from(balance_model).where(
                balance_model.user_id == user_id, balance_model.balance != 0
            )
        )
        if nonzero:
            return True
    return False


async def _check_can_retire(session: AsyncSession, user: BotUser) -> None:
    if user.role != Role.USER.value or int(user.telegram_id) in set(get_settings().admin_ids or ()):
        raise OwnerLinkError(ACCOUNT_HAS_ROLE)
    if await session.scalar(select(ResellerProfile.id).where(ResellerProfile.user_id == int(user.id))):
        raise OwnerLinkError(ACCOUNT_HAS_ROLE)
    if user.is_blocked:
        raise OwnerLinkError(ACCOUNT_BLOCKED)
    if await _has_history(session, user):
        raise OwnerLinkError(ACCOUNT_HAS_HISTORY)


async def _retire_account(session: AsyncSession, user: BotUser, *, shop_id: int) -> None:
    telegram_id = int(user.telegram_id)
    user.telegram_id = retired_telegram_id(int(user.id))
    note = f"حساب تلگرام {telegram_id} به فروشگاه #{int(shop_id)} منتقل شد؛ این ردیف بایگانی است."
    user.staff_note = f"{note}\n{user.staff_note}" if user.staff_note else note
    # The unique Telegram id must be free before the owner row takes it.
    await session.flush()


async def _link(
    session: AsyncSession, *, shop_id: int, telegram_id: int, username: str | None, full_name: str | None, now: datetime
) -> LinkedOwner:
    owner = await session.scalar(select(BotUser).where(BotUser.id == shop_id).with_for_update())
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    if owner is None or profile is None:
        raise OwnerLinkError(SHOP_NOT_FOUND)
    if not needs_owner_link(owner):
        raise OwnerLinkError(ALREADY_LINKED)
    if telegram_id in set(get_settings().admin_ids or ()):
        raise OwnerLinkError(ACCOUNT_HAS_ROLE)
    current = await session.scalar(select(BotUser).where(BotUser.telegram_id == telegram_id).with_for_update())
    retired_id = None
    if current is not None:
        await _check_can_retire(session, current)
        await _retire_account(session, current, shop_id=shop_id)
        retired_id = int(current.id)
    owner.telegram_id = telegram_id
    if username:
        owner.username = username
    if full_name:
        owner.full_name = full_name
    if owner.join_notified_at is None:
        # The shop owner is not a new member of the main bot.
        owner.join_notified_at = now
    label = profile.web_username or profile.pg_admin_username or str(shop_id)
    return LinkedOwner(shop_id=shop_id, shop_label=label, retired_user_id=retired_id)


def _valid_telegram_id(telegram_id: object) -> int:
    if type(telegram_id) is not int or not 0 < telegram_id <= TELEGRAM_ID_MAX:
        raise OwnerLinkError(LINK_EXPIRED)
    return telegram_id


async def redeem_owner_link(
    session: AsyncSession,
    *,
    token: str,
    telegram_id: int,
    username: str | None = None,
    full_name: str | None = None,
    now: datetime | None = None,
) -> LinkedOwner:
    """Give the shop behind ``token`` the Telegram account ``telegram_id``, in one transaction.

    A refusal rolls everything back, the link included, so the owner may retry from another account.
    """
    now = now or datetime.now(timezone.utc)
    telegram_id = _valid_telegram_id(telegram_id)
    try:
        shop_id = await _claim_link(session, (token or "").strip(), now)
        linked = await _link(
            session, shop_id=shop_id, telegram_id=telegram_id, username=username, full_name=full_name, now=now
        )
        await session.commit()
    except OwnerLinkError:
        await rollback_quiet(session)
        raise
    except IntegrityError as exc:
        # Another update created an account for this Telegram id between the lookup and the commit.
        await rollback_quiet(session)
        logger.warning("owner telegram link collided tg=%s", telegram_id, exc_info=True)
        raise OwnerLinkError(TRY_AGAIN) from exc
    logger.info(
        "owner telegram link used shop=%s retired_user=%s", linked.shop_id, linked.retired_user_id
    )
    return linked
