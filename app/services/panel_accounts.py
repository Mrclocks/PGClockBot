"""PasarGuard accounts sold without a bot customer: find one, create one from a plan, renew one, read its link.

Every lookup is limited to the accounts the shop may touch: its own panel admin's, or for the platform the bot's
admin and the admins the owner allowed (``service_import``). Nothing here writes a local service row.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan, ResellerCharge, UserService
from app.services.account_hold_guard import defer_reenable_to_holds
from app.services.formatting import format_bytes, format_date, format_expire_short, parse_expire, status_label_plain
from app.services.fresh_period import RESET_DENIED, FreshPeriod, fresh_period
from app.services.panel_identity import still_on_panel
from app.services.pasarguard import PasarGuardError, build_user_modify_payload, user_subscription_url
from app.services.payg_gate import (
    charge_shop_changes,
    finish_charge,
    finish_charges,
    read_template_volume,
    service_edit_changes,
    settle_failed_charges,
    shop_charges_at_creation,
)
from app.services.pg_access import staff_user_actions
from app.services.plan_user_create import (
    GB,
    PlanUserOrder,
    PlanUserRefused,
    create_plan_user,
    shop_panel_client,
)
from app.services.provision_gate import (
    ProvisionError,
    assert_provision_modify,
    hold_user_change,
    new_hold_key,
    settle_failed_hold,
)
from app.services.service_import import Reason, VerifiedService, existing_rows
from app.services.service_import_assign import (
    KIND_LINK,
    KIND_USERNAME,
    AssignRefused,
    ServiceLookup,
    parse_lookup,
    verify_lookup,
)
from app.services.service_import_config import read_settings
from app.services.users import get_all_settings
from app.services.volume_allocation import HeldVolume, grant_volume_hold, release_volume_hold

logger = logging.getLogger(__name__)

# A panel read or write that did not give an answer to rely on.
PANEL_ERRORS = (PasarGuardError, httpx.HTTPError, TimeoutError)
NOT_REACHABLE = "پنل پاسارگارد جواب نداد. کمی بعد دوباره تلاش کنید."
ACCOUNT_GONE = "این اکانت در پنل پیدا نشد یا عوض شده است. دوباره آن را پیدا کنید."
NOT_YOURS = (
    "اکانتی با این مشخصات پیدا نشد یا مال ادمین دیگری از پنل است. ادمین‌های مجاز را مدیر اصلی در تنظیمات "
    "«افزودن سرویس قبلی» تعیین می‌کند."
)
OTHER_SHOP = "این اکانت به فروشگاه دیگری وصل است."


@dataclass(frozen=True, slots=True)
class PanelAccount:
    """An account the shop may renew, and the bot customer's service on it when there is one."""

    user_id: int
    username: str
    record: dict[str, Any]
    service: UserService | None = None

    @property
    def used_bytes(self) -> int:
        return _count(self.record.get("used_traffic"))

    @property
    def limit_bytes(self) -> int:
        return _count(self.record.get("data_limit"))

    @property
    def status(self) -> str:
        return status_label_plain(self.record.get("status"))

    @property
    def usage(self) -> str:
        limit = format_bytes(self.limit_bytes) if self.limit_bytes else "نامحدود"
        return f"{format_bytes(self.used_bytes)} از {limit}"

    @property
    def expire(self) -> str:
        end = expires_at(self.record)
        # The state already says that the account has expired.
        return format_date(end) if end and end <= datetime.now(timezone.utc) else format_expire_short(self.record.get("expire"))


def _count(raw: object) -> int:
    return max(0, raw) if isinstance(raw, int) and not isinstance(raw, bool) else 0


def read_lookup(raw: object) -> ServiceLookup:
    """What staff sent: a subscription link when it looks like one, else a panel username."""
    text = str(raw or "").strip()
    return parse_lookup(KIND_LINK if "/" in text else KIND_USERNAME, text)


async def _own_service(session: AsyncSession, shop_id: int | None, found: VerifiedService) -> UserService | None:
    rows = await existing_rows(session, found)
    if any(row.shop_id != shop_id or row.shop_needs_review for row in rows):
        raise PlanUserRefused(OTHER_SHOP)
    return next((row for row in rows if row.pg_user_id == found.panel_id), None)


async def find_account(session: AsyncSession, shop_id: int | None, lookup: ServiceLookup) -> PanelAccount:
    """The account behind a link or name; ``ValueError`` with a safe message when the shop may not touch it."""
    config = read_settings(await get_all_settings(session, reseller_id=shop_id))
    # The panel is asked with no transaction open.
    await session.commit()
    try:
        found = await verify_lookup(session, lookup, shop_id, config)
    except AssignRefused as exc:
        if exc.reason in (Reason.NOT_FOUND, Reason.ADMIN_NOT_ALLOWED):
            raise PlanUserRefused(NOT_YOURS) from None
        raise
    service = await _own_service(session, shop_id, found)
    return PanelAccount(found.panel_id, str(found.record.get("username") or "")[:128], found.record, service)


async def account_by_id(session: AsyncSession, shop_id: int | None, user_id: int) -> PanelAccount:
    """The same account again, with every check of ``find_account`` repeated."""
    record = await read_account(session, shop_id, user_id=user_id)
    if record is None:
        raise PlanUserRefused(ACCOUNT_GONE)
    account = await find_account(session, shop_id, ServiceLookup(KIND_USERNAME, str(record.get("username") or "")))
    if account.user_id != int(user_id):
        raise PlanUserRefused(ACCOUNT_GONE)
    return account


async def read_account(
    session: AsyncSession, shop_id: int | None, *, user_id: int | None = None, username: str | None = None
) -> dict[str, Any] | None:
    """The live panel record, or None when the panel says there is none. ``ValueError`` when it does not answer."""
    client = await shop_panel_client(session, shop_id)
    await session.commit()
    try:
        record = (
            await client.get_user_by_id(int(user_id), use_cache=False) if user_id
            else await client.get_user_by_username(str(username))
        )
    except PANEL_ERRORS as exc:
        if getattr(exc, "status_code", None) == HTTPStatus.NOT_FOUND:
            return None
        logger.warning("panel account read failed (%s)", type(exc).__name__)
        raise PlanUserRefused(NOT_REACHABLE) from None
    return record if isinstance(record, dict) else None


def account_link(record: dict[str, Any] | None) -> str | None:
    return user_subscription_url(record)


def expires_at(record: dict[str, Any]) -> datetime | None:
    return parse_expire(record.get("expire") or record.get("expire_date"))


async def create_account(session: AsyncSession, order: PlanUserOrder) -> int | None:
    """Create the account; returns its panel id."""
    created = await create_plan_user(session, order)
    await finish_charge(session, created.charge)
    return created.user_id


@dataclass(frozen=True, slots=True)
class Renewal:
    """A fresh period of ``plan`` for an account, from now."""

    account: PanelAccount
    plan: Plan
    shop_id: int | None
    staff: dict
    renews_until: datetime | None
    charge_key: str


async def _renewal_volume(client: Any, plan: Plan) -> int:
    """The new data limit in bytes; 0 is unlimited."""
    if plan.data_limit_gb is not None:
        return int(float(plan.data_limit_gb) * GB)
    return (await read_template_volume(client, int(plan.pg_template_id)))[0] if plan.pg_template_id else 0


async def _hold_and_charge(
    session: AsyncSession, client: Any, renewal: Renewal, period: FreshPeriod, expire_ts: int
) -> tuple[HeldVolume | None, list[ResellerCharge]]:
    """The gate, the volume hold and the charge of a new period; nothing is written to the panel yet."""
    account, shop_id = renewal.account, renewal.shop_id
    await assert_provision_modify(
        session, renewal.staff, data_limit=period.data_limit, expire_ts=expire_ts, data_limit_changed=True,
        expire_changed=True,
    )
    hold = await hold_user_change(
        session, client, account.user_id, shop_id=shop_id, new_limit=period.data_limit,
        resets_usage=period.resets_usage, key=new_hold_key("hand-renew"),
    )
    if not await shop_charges_at_creation(session, shop_id):
        return hold, []
    changes = service_edit_changes(
        renew=True, current_limit=account.limit_bytes, new_limit=period.volume_bytes, current_expire=None,
        new_expire=expire_ts, reset=False, now_ts=int(time.time()),
    )
    try:
        charges = await charge_shop_changes(
            session, shop_id=shop_id, changes=changes, request_key=renewal.charge_key, pg_username=account.username,
            panel_target={"username": account.username, "plan_id": int(renewal.plan.id)}, created_by="hand-sale",
        )
    except ProvisionError:
        await release_volume_hold(session, hold)
        await session.commit()
        raise
    return hold, charges


async def renew_account(session: AsyncSession, renewal: Renewal) -> None:
    """Give the account a fresh period: the plan's full volume and its end date, in one panel write.

    ``PlanUserRefused`` means nothing was sent; any other error came from the panel.
    """
    account = renewal.account
    client = await shop_panel_client(session, renewal.shop_id)
    expire_ts = int(renewal.renews_until.timestamp()) if renewal.renews_until else 0
    try:
        volume = await _renewal_volume(client, renewal.plan)
    except ProvisionError as exc:
        raise PlanUserRefused(exc.message) from exc
    try:
        period = fresh_period(account.record, volume)
    except ValueError as exc:
        raise PlanUserRefused(str(exc)) from None
    if period.resets_usage and not staff_user_actions(renewal.staff).get("reset_usage"):
        raise PlanUserRefused(RESET_DENIED)
    try:
        hold, charges = await _hold_and_charge(session, client, renewal, period, expire_ts)
    except ProvisionError as exc:
        raise PlanUserRefused(exc.message) from exc
    # A held account stays off; releasing the hold turns it on with the new period.
    is_held = bool(await defer_reenable_to_holds(session, [account.user_id]))
    await session.commit()
    try:
        if period.resets_usage:
            await client.reset_user_by_id(account.user_id)
        await client.modify_user_by_id(account.user_id, build_user_modify_payload(
            data_limit=period.data_limit, expire_ts=expire_ts, status=None if is_held else "active",
        ))
    except Exception as exc:
        await settle_failed_hold(session, hold, exc, panel_touched=True)
        await settle_failed_charges(session, charges, exc, panel_touched=True)
        raise
    await grant_volume_hold(session, hold)
    await session.commit()
    await finish_charges(session, charges)


async def service_on_account(session: AsyncSession, shop_id: int | None, user_id: int) -> int | None:
    """The bot customer's service on this account in this shop, if any."""
    in_shop = UserService.shop_id.is_(None) if shop_id is None else UserService.shop_id == int(shop_id)
    return await session.scalar(
        select(UserService.id).where(UserService.pg_user_id == int(user_id), in_shop, still_on_panel()).order_by(UserService.id).limit(1)
    )
