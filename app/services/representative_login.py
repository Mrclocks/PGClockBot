"""What a representative hands to a sub-representative with its login: addresses, name, password, Telegram link.

The web panel, the bot and the Mini App show the same card once; nothing of it is stored.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services import representative_desk as desk
from app.services.bot_links import bot_deep_link
from app.services.miniapp_main_app import platform_bot_username
from app.services.owner_telegram_link import LINK_TTL, OwnerLinkError
from app.services.pg_panel_access import pg_login_open
from app.services.resellers import get_reseller_panel_base_url, get_reseller_pg_panel_base_url

logger = logging.getLogger(__name__)

LINK_MINUTES = int(LINK_TTL.total_seconds() // 60)
BOT_UNKNOWN = "نام ربات اصلی هنوز معلوم نیست؛ کمی بعد دوباره تلاش کنید"


@dataclass(frozen=True, slots=True)
class LoginCard:
    username: str
    password: str
    web_url: str
    # Empty while the panel login is closed for this sub-representative.
    pg_url: str
    # Empty once Telegram is connected, or while no link can be made.
    telegram_url: str


async def telegram_url(session: AsyncSession, staff: Mapping[str, Any], principal_id: int) -> str:
    """A fresh link that makes whoever opens it the owner of this shop in Telegram; ``ValueError`` when refused."""
    issued = await desk.telegram_link(session, staff, principal_id)
    url = bot_deep_link(platform_bot_username(), issued.start_payload)
    if url is None:
        raise ValueError(BOT_UNKNOWN)
    return url


async def login_card(
    session: AsyncSession, staff: Mapping[str, Any], principal_id: int, login: tuple[str, str]
) -> LoginCard:
    """The login a representative passes on, with the Telegram link until one is connected."""
    family = await desk.managed_family(session, staff, principal_id)
    child = await desk.child_card(session, family)
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == family.child_shop_id))
    link = ""
    if not child.has_telegram:
        try:
            link = await telegram_url(session, staff, principal_id)
        except (OwnerLinkError, ValueError):
            logger.info("login card without a Telegram link principal=%s", principal_id, exc_info=True)
    return await card_for(session, profile, login, telegram_url=link)


async def card_for(
    session: AsyncSession, profile: ResellerProfile | None, login: tuple[str, str], *, telegram_url: str = ""
) -> LoginCard:
    return LoginCard(
        username=login[0], password=login[1], web_url=await get_reseller_panel_base_url(session) or "",
        pg_url=(await get_reseller_pg_panel_base_url(session) or "") if pg_login_open(profile) else "",
        telegram_url=telegram_url,
    )


def login_lines(card: LoginCard) -> list[str]:
    """Addresses, name and password as Telegram HTML lines."""
    lines = [f"وب‌پنل: {html.escape(card.web_url)}"] if card.web_url else []
    lines += [f"پاسارگارد: {html.escape(card.pg_url)}"] if card.pg_url else []
    return [
        *lines, f"نام کاربری: <code>{html.escape(card.username)}</code>", f"رمز: <code>{html.escape(card.password)}</code>",
    ]
