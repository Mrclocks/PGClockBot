"""Who acts on a PasarGuard screen of the bot, resolved from the signed-in person on every tap.

The same chain as the web panel: the person's principal, the page their role opens, then the exact action. Screens
of the platform account (admins, roles, bulk changes) also need the owner's own principal.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.action_reasons import bot_actor
from app.services.bot_pg_page_authz import authorize_bot_pg_page
from app.services.bot_pg_user_authz import BotPgUserAction, BotPgUserGate, authorize_bot_pg_user_op
from app.services.pg_user_scope import is_full_pg_owner
from app.services.shop_scope import is_platform_admin
from app.services.staff_audit import StaffActor


@dataclass(frozen=True, slots=True)
class PgContext:
    """The update as the middlewares resolved it; nothing here comes from callback data."""

    session: AsyncSession
    db_user: BotUser
    state: FSMContext
    is_reseller_bot: bool = False
    reseller_profile_id: int | None = None
    reseller_owner_id: int | None = None

    @property
    def log_actor(self) -> StaffActor:
        return bot_actor(self.db_user, shop_id=self.reseller_owner_id if self.is_reseller_bot else None)

    def _identity(self) -> dict[str, Any]:
        return {
            "db_user": self.db_user, "is_reseller_bot": self.is_reseller_bot,
            "reseller_profile_id": self.reseller_profile_id, "reseller_owner_id": self.reseller_owner_id,
        }

    async def page(self, page: str, *, owner_only: bool = False) -> PgActor:
        """The actor for a panel page; ``ValueError`` with a safe message when the role does not open it."""
        gate = await authorize_bot_pg_page(self.session, page=page, owner_only=owner_only, **self._identity())
        if not gate.allowed or gate.staff is None:
            raise ValueError(gate.user_message or feedback.ACTION_NOT_ALLOWED)
        return PgActor(staff=gate.staff, client=gate.pg_client)

    async def panel_owner(self) -> PgActor:
        """The platform account while it is the PasarGuard owner: roles and bulk changes."""
        actor = await self.page("pg_admins", owner_only=True)
        if not (is_platform_admin(actor.staff) and is_full_pg_owner(actor.staff)):
            raise ValueError(feedback.SYSTEM_OWNER_REQUIRED)
        return actor

    async def user_gate(self, action: BotPgUserAction, user_id: int | None = None) -> BotPgUserGate:
        """The checked user (or list) with the actor's own client; ``ValueError`` when it is not theirs."""
        gate = await authorize_bot_pg_user_op(self.session, action=action, pg_user_id=user_id, **self._identity())
        if not gate.allowed:
            raise ValueError(gate.user_message or feedback.ACTION_NOT_ALLOWED)
        return gate


@dataclass(frozen=True, slots=True)
class PgActor:
    staff: dict[str, Any]
    client: Any


class PgContextMiddleware(BaseMiddleware):
    """Hands a router's handlers the resolved update as one ``ctx`` argument."""

    async def __call__(
        self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]], event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        data["ctx"] = PgContext(
            session=data["session"], db_user=data["db_user"], state=data["state"],
            is_reseller_bot=bool(data.get("is_reseller_bot")), reseller_profile_id=data.get("reseller_profile_id"),
            reseller_owner_id=data.get("reseller_owner_id"),
        )
        return await handler(event, data)
