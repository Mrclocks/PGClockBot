"""The staff acting on a rewards screen (invite gift, random and automatic discounts) and its shop.

The shop always comes from the signed-in person through ``resolve_feature_staff`` and the feature's
own scope rule, the same one its web page uses; never from callback data.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.admin_menu_entries import REWARDS_HUB_CALLBACK
from app.bot.feature_staff import resolve_feature_staff
from app.bot.form_wizard import BotContext
from app.bot.reseller_hub_groups import back_callback_for
from app.services.shop_scope import ShopScopeError


@dataclass(frozen=True, slots=True)
class FeatureActor:
    staff: dict
    shop_id: int | None
    shop_action: str

    @property
    def hub_back(self) -> str:
        """Where the feature's own screen leads back: the owner's rewards hub or the shop's rewards group."""
        return REWARDS_HUB_CALLBACK if self.shop_id is None else back_callback_for(self.shop_action)


async def feature_actor(
    session: AsyncSession,
    ctx: BotContext,
    *,
    permission: str,
    scope: Callable[[dict], int | None],
    shop_action: str,
) -> FeatureActor | None:
    """The actor, or None when the person lacks ``permission`` or a shop to act for."""
    staff = await resolve_feature_staff(
        session, ctx.db_user, permission, is_reseller_bot=ctx.is_reseller_bot, reseller_owner_id=ctx.reseller_owner_id
    )
    if not staff:
        return None
    try:
        shop_id = scope(staff)
    except (PermissionError, ShopScopeError):
        return None
    return FeatureActor(staff=staff, shop_id=shop_id, shop_action=shop_action)
