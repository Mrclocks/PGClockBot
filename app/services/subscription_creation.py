"""Creating a subscription and, when staff name one, handing it to a customer of their own shop in the same step."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.bot_user_admin import may_manage_customer_services
from app.services.customer_action_notices import NoticeTarget, notify_customers
from app.services.db_safe import rollback_quiet
from app.services.pg_user_write import PgUserSaved, create_pg_user
from app.services.service_import_assign import (
    KIND_USERNAME,
    NO_PERMISSION,
    AssignRequest,
    AssignResult,
    assign_existing_service,
    assignable_shop,
    may_assign_existing_services,
    parse_lookup,
)
from app.services.shop_membership import shop_member_clause
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
from app.services.telegram_target import ID_NOT_FOUND, find_target_user

logger = logging.getLogger(__name__)

LINK_REASON = "هنگام ساخت اشتراک"
LINK_FAILED = "خطای داخلی"
NO_PANEL_ID = "پنل شناسهٔ اشتراک را برنگرداند"
NOTICE_ACTION = "service_created"


@dataclass(frozen=True, slots=True)
class CreatedSubscription:
    """``link_error`` says why a subscription that does exist was not handed to the customer."""

    saved: PgUserSaved
    customer: str = ""
    link_error: str = ""
    may_link_later: bool = False

    @property
    def message(self) -> str:
        text = f"کاربر {self.saved.username} ساخته شد{self.saved.charged}"
        return f"{text} و به «{self.customer}» وصل شد" if self.customer else text

    @property
    def warning(self) -> str:
        """What is left to do; empty when nothing went wrong."""
        if not self.link_error:
            return ""
        next_step = "از کارتش «وصل به مشتری» را بزنید" if self.may_link_later else "لینکش را از کارتش برای مشتری بفرستید"
        return f"اشتراک ساخته شد ولی به مشتری وصل نشد: {self.link_error}. دوباره نسازید؛ {next_step}."


def may_name_customer(staff: dict | None) -> bool:
    """Whoever sees the shop's customer services may hand over what they make; an older service needs its own right."""
    return may_manage_customer_services(staff)


async def _customer_named(session: AsyncSession, staff: dict, text: str) -> BotUser:
    """The customer of the staff's own shop who may receive a service; checked before anything is created."""
    if not may_name_customer(staff):
        raise ValueError(NO_PERMISSION)
    try:
        user = await find_target_user(session, text, scope=shop_member_clause(resolve_shop_scope_id(staff)))
        await assignable_shop(session, staff, user, is_just_created=True)
    except ShopScopeError as exc:
        raise ValueError(exc.message) from None
    return user


async def _hand_over(
    session: AsyncSession, staff: dict, saved: PgUserSaved, customer_id: int, *, notify_customer: bool
) -> AssignResult:
    if not saved.user_id:
        raise ValueError(NO_PANEL_ID)
    # Read again: the creation may have rolled the session back, which empties what was loaded before it.
    user = await session.get(BotUser, customer_id)
    if user is None:
        raise ValueError(ID_NOT_FOUND)
    request = AssignRequest(
        lookup=parse_lookup(KIND_USERNAME, saved.username), expected_panel_user_id=saved.user_id, reason=LINK_REASON,
        is_just_created=True,
    )
    linked = await assign_existing_service(session, staff=staff, user=user, request=request)
    if notify_customer and linked.is_new and user.telegram_id:
        target = NoticeTarget(
            int(user.id), int(user.telegram_id), linked.shop_id, linked.panel_username, linked.service_id
        )
        await notify_customers(session, [target], action=NOTICE_ACTION, reason="")
    return linked


async def create_subscription(
    session: AsyncSession, client: Any, staff: dict, form: Mapping[str, Any], *,
    group_ids: Iterable[int] = (), default_note: str, notify_customer: bool = True,
) -> CreatedSubscription:
    """Create the user the form describes; ``customer`` of the form, a Telegram id or username, is optional.

    A wrong customer refuses the whole form before the panel is asked for anything. Once the subscription exists,
    a failed hand-over is reported beside it and never as a failed creation, so nobody creates and pays twice.
    """
    text = str(form.get("customer") or "").strip()
    user = await _customer_named(session, staff, text) if text else None
    customer_id, name = (int(user.id), str(user.full_name or user.username or user.telegram_id)) if user else (0, "")
    saved = await create_pg_user(session, client, staff, form, group_ids=group_ids, default_note=default_note)
    if not customer_id:
        return CreatedSubscription(saved)
    try:
        await _hand_over(session, staff, saved, customer_id, notify_customer=notify_customer)
    except (ValueError, PermissionError, ShopScopeError) as exc:
        await rollback_quiet(session)
        error = str(exc).rstrip(". ")
    except Exception:  # noqa: BLE001 - the subscription exists and is paid; the answer must say so
        await rollback_quiet(session)
        logger.exception("handing a new subscription to its customer failed pg_user_id=%s", saved.user_id)
        error = LINK_FAILED
    else:
        return CreatedSubscription(saved, customer=name)
    return CreatedSubscription(saved, link_error=error, may_link_later=may_assign_existing_services(staff))
