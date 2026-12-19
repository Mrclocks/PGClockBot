"""Bind a shop owner's real Telegram account from the main bot (``/start olink_<token>``)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.owner_telegram_link import (
    LINKED_TEXT,
    MAIN_BOT_ONLY,
    START_PATTERN,
    START_PREFIX,
    OwnerLinkError,
    redeem_owner_link,
)

router = Router(name="owner_telegram_link")


@router.message(CommandStart(deep_link=True, magic=F.args.regexp(START_PATTERN)))
async def link_owner_account(
    message: Message, command: CommandObject, session: AsyncSession, is_reseller_bot: bool = False
) -> None:
    """Make the sender's Telegram account the owner account of the shop the link was issued for."""
    if is_reseller_bot or message.from_user is None:
        await message.answer(MAIN_BOT_ONLY)
        return
    try:
        linked = await redeem_owner_link(
            session,
            token=(command.args or "").removeprefix(START_PREFIX),
            telegram_id=int(message.from_user.id),
            username=message.from_user.username,
            full_name=message.from_user.full_name,
        )
    except OwnerLinkError as exc:
        await message.answer(str(exc))
        return
    await message.answer(LINKED_TEXT.format(shop=linked.shop_label))
