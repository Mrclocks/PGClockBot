"""Who may manage a bot's channels from the bot itself.

On the platform bot only the Owner principal may; on a shop's bot the shop's staff (owner or bot admins) with the
``channel_posts`` permission, for that shop only. The tenant always comes from the bot that received the update,
never from callback data, and is resolved again on every tap.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import can_shop_feature, is_bot_owner_principal
from app.db.models import BotUser
from app.services.reseller_access import load_reseller_actor
from app.services.shop_channels import CHANNEL_PERMISSION


@dataclass(frozen=True, slots=True)
class ChannelTenant:
    """The tenant whose channels a staff member manages: the platform (``shop_id`` None) or one shop."""

    shop_id: int | None


async def channel_tenant(
    session: AsyncSession,
    db_user: BotUser | None,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> ChannelTenant | None:
    """The tenant ``db_user`` may manage channels for in this bot, or ``None`` (deny by default)."""
    if db_user is None:
        return None
    if is_reseller_bot:
        owner_id, profile = await load_reseller_actor(
            session, db_user, is_reseller_bot=True, reseller_owner_id=reseller_owner_id
        )
        if owner_id and profile and can_shop_feature(CHANNEL_PERMISSION, profile=profile, db_user=db_user):
            return ChannelTenant(int(owner_id))
        return None
    if await is_bot_owner_principal(session, db_user, is_reseller_bot=False):
        return ChannelTenant(None)
    return None


async def tenant_of_telegram_user(
    session: AsyncSession,
    telegram_id: int | None,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> ChannelTenant | None:
    """``channel_tenant`` for a person known only by Telegram id (the admin who promoted the bot)."""
    if not telegram_id:
        return None
    person = await session.scalar(select(BotUser).where(BotUser.telegram_id == int(telegram_id)))
    return await channel_tenant(
        session, person, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
