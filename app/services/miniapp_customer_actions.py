"""What a shop's staff change about a customer from the Mini App: purse, points, access, messages, new people.

Each action loads the customer inside the staff member's own shop, then hands over to the service the web panel uses.
Amounts, limits and permissions are checked there, so the two places cannot differ.
"""

from __future__ import annotations

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.account_block import set_account_block
from app.services.account_hold_actions import disable_customer, enable_customer
from app.services.action_reasons import clean_reason, log_reasoned_action
from app.services.bot_user_admin import admin_adjust_user_wallet, admin_create_bot_user, parse_admin_wallet_amount
from app.services.loyalty import admin_adjust_points
from app.services.manual_adjust_notices import schedule_points_notice, schedule_wallet_notice
from app.services.message_buttons import shop_may_link
from app.services.miniapp_customers import scoped_customer
from app.services.miniapp_staff import MiniStaff
from app.services.miniapp_staff_actor import desk_staff
from app.services.notifications import actor_label_from_staff
from app.services.reseller_wallet import adjust_reseller_wallet, load_reseller_profile, schedule_followups
from app.services.shop_customer_block import set_shop_block
from app.services.shop_manual_adjust import parse_reason, parse_request_key, parse_whole_number
from app.services.shop_points_adjust import POINTS_MAX, adjust_shop_points, parse_points_request
from app.services.shop_wallet_adjust import adjust_shop_wallet, parse_request
from app.services.staff_action_claims import ClaimedAction, run_once
from app.services.staff_audit import actor_from_staff
from app.services.user_card import USER_CARD_PERMISSION
from app.services.users_quick import send_staff_dm, staff_message_text

DIRECTIONS = frozenset({"credit", "debit"})
BAD_DIRECTION = "نوع تغییر نامعتبر است"
UNREACHABLE = "پیام نرسید؛ این کاربر ربات را شروع نکرده یا آن را بسته است"


async def _loaded(session: AsyncSession, who: MiniStaff, customer_id: int) -> tuple[dict, BotUser]:
    who.require(USER_CARD_PERMISSION)
    staff = await desk_staff(session, who)
    return staff, await scoped_customer(session, staff, customer_id)


async def _platform_wallet(
    session: AsyncSession, staff: dict, user: BotUser, *, amount: int, mode: str, reason: str, request_key: str
) -> int:
    actor = actor_label_from_staff(staff)
    if await load_reseller_profile(session, int(user.id)) is not None:
        # A reseller's wallet is also what their pay-as-you-go shop is billed from.
        change = await adjust_reseller_wallet(
            session, user, amount, mode=mode, actor=actor, note=reason, idempotency_key=f"mini:{request_key}"
        )
        schedule_followups(change)
        balance, replayed = int(change.balance_after), bool(change.replayed)
    else:
        done = await admin_adjust_user_wallet(
            session, user, amount, mode=mode, actor=actor, note=reason, request_key=request_key
        )
        balance, replayed = int(done.balance_after), bool(done.replayed)
        schedule_wallet_notice(
            user_id=int(user.id), mode=mode, amount=amount, balance=balance, shop_id=None, replayed=replayed
        )
    if not replayed:
        await log_reasoned_action(
            session, staff, action=f"wallet_{mode}", target_type="customer", target_id=int(user.id), reason=reason,
            amount=amount,
        )
    return balance


async def change_wallet(
    session: AsyncSession, who: MiniStaff, customer_id: int, *, amount: str, mode: str, reason: str, request_key: str
) -> int:
    """Add to or take from the purse the customer has in this shop; returns the new balance."""
    staff, user = await _loaded(session, who, customer_id)
    if who.shop_id is not None:
        request = parse_request(
            customer_id=int(user.id), raw_amount=amount, direction=mode, reason=reason, request_key=request_key
        )
        return int((await adjust_shop_wallet(session, staff=staff, request=request)).balance_after)
    if mode not in DIRECTIONS:
        raise ValueError(BAD_DIRECTION)
    return await _platform_wallet(
        session, staff, user, amount=parse_admin_wallet_amount(amount), mode=mode, reason=parse_reason(reason),
        request_key=parse_request_key(request_key),
    )


async def change_points(
    session: AsyncSession, who: MiniStaff, customer_id: int, *, points: str, mode: str, reason: str, request_key: str
) -> int:
    """Add or take loyalty points in this shop; returns the new balance."""
    staff, user = await _loaded(session, who, customer_id)
    if who.shop_id is not None:
        request = parse_points_request(
            raw_customer_id=int(user.id), raw_points=points, direction=mode, reason=reason, request_key=request_key
        )
        return int((await adjust_shop_points(session, staff=staff, request=request)).balance_after)
    if mode not in DIRECTIONS:
        raise ValueError(BAD_DIRECTION)
    count = parse_whole_number(points, low=1, high=POINTS_MAX, label="امتیاز")
    note = parse_reason(reason)
    change = await admin_adjust_points(
        session, user, count if mode == "credit" else -count, reason=note,
        admin_identity=actor_label_from_staff(staff) or "admin", shop_id=None, request_key=parse_request_key(request_key),
    )
    balance = int(change.tx.balance_after)
    schedule_points_notice(
        user_id=int(user.id), mode=mode, points=count, balance=balance, shop_id=None, replayed=change.replayed
    )
    if not change.replayed:
        await log_reasoned_action(
            session, staff, action=f"points_{mode}", target_type="customer", target_id=int(user.id), reason=note,
            amount=count,
        )
    return balance


async def change_block(session: AsyncSession, who: MiniStaff, customer_id: int, *, blocked: bool, reason: str) -> bool:
    """Shut the customer out of this shop's bot, or let them back in; False when it already was so."""
    staff, user = await _loaded(session, who, customer_id)
    if who.shop_id is not None:
        return await set_shop_block(session, staff=staff, customer_id=int(user.id), blocked=blocked, reason=reason)
    note = clean_reason(reason) if blocked else reason
    return await set_account_block(session, staff, user, blocked=blocked, reason=note)


async def change_hold(session: AsyncSession, who: MiniStaff, customer_id: int, *, held: bool, reason: str) -> None:
    """Turn the account off with all its services keeping their time, or turn it on again."""
    staff, user = await _loaded(session, who, customer_id)
    if held:
        await disable_customer(session, staff, int(user.id), reason)
    else:
        await enable_customer(session, staff, int(user.id))


async def message_customer(session: AsyncSession, who: MiniStaff, customer_id: int, *, text: str, request_key: str) -> bool:
    """Send one message through this shop's bot as a ticket; False when the same window already sent it."""
    staff, user = await _loaded(session, who, customer_id)
    # Checked before the claim, so a text that is refused can be corrected and sent from the same window.
    staff_message_text(text, allow_links=await shop_may_link(session, who.shop_id))

    async def send() -> None:
        try:
            await send_staff_dm(
                session, user, text, shop_id=who.shop_id, actor=actor_label_from_staff(staff),
                sender_tg=int(who.user.telegram_id or 0),
            )
        except (TelegramForbiddenError, TelegramBadRequest):
            raise ValueError(UNREACHABLE) from None
        await session.commit()

    return await run_once(
        session, actor_from_staff(staff, shop_id=who.shop_id),
        ClaimedAction("customer_message", "customer", int(user.id)), request_key=request_key, work=send,
    )


async def create_customer(
    session: AsyncSession, who: MiniStaff, *, telegram_id: str, full_name: str, username: str
) -> int:
    """Register a person in this shop by their Telegram id; the id itself keeps it from happening twice."""
    who.require(USER_CARD_PERMISSION)
    staff = await desk_staff(session, who)
    number = parse_whole_number(telegram_id, low=1, high=10**12 - 1, label="شناسهٔ تلگرام")
    user = await admin_create_bot_user(
        session, telegram_id=number, username=username.strip() or None, full_name=full_name.strip() or None, staff=staff
    )
    return int(user.id)


