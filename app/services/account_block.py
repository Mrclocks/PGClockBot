"""The platform owner blocks a person in every shop of the platform, or lets them back in.

A shop blocks its own customer in itself only (``shop_customer_block``).
"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.account_hold_guard import UNBLOCK_REFUSAL, customer_hold_open
from app.services.notifications import actor_label_from_staff, notify_account_edit
from app.services.platform_identity import is_explicit_owner_staff
from app.services.shop_scope import assert_bot_user_in_scope
from app.services.staff_audit import REASON_MAX, actor_from_staff, add_staff_action
from app.services.users import is_protected_admin

OWNER_ONLY = "مسدود کردن حساب فقط با مدیر اصلی است"
PROTECTED = "مسدود کردن ادمین مجاز نیست"


async def set_account_block(session: AsyncSession, staff: dict, user: BotUser, *, blocked: bool, reason: str = "") -> bool:
    """Block or unblock the account; False when it already was so. Raises ``PermissionError`` or ``ValueError``."""
    if not is_explicit_owner_staff(staff):
        raise PermissionError(OWNER_ONLY)
    assert_bot_user_in_scope(staff, user)
    if is_protected_admin(user):
        raise ValueError(PROTECTED)
    if not blocked and await customer_hold_open(session, int(user.id), None):
        raise ValueError(UNBLOCK_REFUSAL)
    note = " ".join(reason.split())[:REASON_MAX] or None
    changed = await session.execute(
        update(BotUser).where(BotUser.id == int(user.id), BotUser.is_blocked.is_(not blocked)).values(is_blocked=blocked)
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        await session.commit()
        return False
    add_staff_action(
        session, actor_from_staff(staff, shop_id=None), action="customer_block" if blocked else "customer_unblock",
        target_type="customer", target_id=int(user.id), reason=note,
    )
    await session.commit()
    await session.refresh(user)
    await notify_account_edit(
        session, user=user, event="block" if blocked else "unblock", reason=note, actor=actor_label_from_staff(staff)
    )
    return True
