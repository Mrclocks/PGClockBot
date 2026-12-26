"""Hand a representative's customers over before the representative is removed.

PasarGuard keeps the users of a deleted admin without an owner, and the bot would lose the customers' wallets
of that shop. So every removal first stops the shop from selling, gives its panel users, customers, services,
open work and wallet balances to the shop that takes over, and only then lets the caller delete the admin.

Nothing is taken from a customer: volume, time, link and used traffic stay as they are. Every step can be
repeated. A closing that fails puts the representative's own account back as it was, and so does the job
``shop_closing`` after a restart; customers who moved already stay moved and the next try goes on from there.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AccountHold, OrgPrincipal, PgAdminSubscription, ResellerProfile, Setting, UserService
from app.services.account_hold_guard import OPEN_STATUSES as OPEN_HOLDS
from app.services.db_safe import rollback_quiet
from app.services.panel_identity import still_on_panel
from app.services.panel_ownership import OWNER_BATCH, give_users, users_of_admin, users_on_panel
from app.services.pasarguard import PasarGuardError
from app.services.pg_role_ceiling import RoleCeilingError, load_creator_ceiling
from app.services.shop_access_cut import bring_users_back, parse_id_list
from app.services.shop_closing_rows import MovedMoney, drop_unpaid, move_rows, move_wallets, open_work

logger = logging.getLogger(__name__)

CLOSING_KEY = "shop_closing:"
# Users can appear while the list is moved (the representative works on the panel itself); a few looks are enough.
MAX_LOOKS = 4
PANEL_ERRORS = (PasarGuardError, httpx.HTTPError, asyncio.TimeoutError)
WALLET_REASON = "انتقال موجودی از فروشگاه بسته‌شده"

BUSY_MSG = "حذف یک نمایندگی دیگر در حال انجام است؛ چند لحظهٔ دیگر دوباره بزنید."
HELD_MSG = "این نمایندگی «غیرفعال‌سازی حساب» دارد؛ اول آن را بردارید، بعد حذف کنید."
PANEL_MSG = (
    "پاسارگارد جواب نداد یا اجازه نداد؛ نمایندگی حذف نشد. مشتری‌هایی که منتقل شده‌اند سر جایشان می‌مانند. "
    "چند لحظهٔ دیگر دوباره تلاش کنید تا ادامه پیدا کند."
)
NOT_BACK_ON_MSG = "پاسارگارد روشن شدن چند مشتری را تأیید نکرد؛ نمایندگی حذف نشد. دوباره تلاش کنید."
STILL_SELLING_MSG = "هنگام انتقال، کاربر تازه‌ای در پنل این نماینده ساخته شد؛ نمایندگی حذف نشد. دوباره تلاش کنید."

_closing = asyncio.Lock()


class ShopNotClosed(ValueError):
    """The representative was not removed; the message says why and is safe to show."""


@dataclass(slots=True)
class HandedOver:
    """What the shop that took over received, for the owner to settle with the representative."""

    services: int = 0
    money: MovedMoney = field(default_factory=MovedMoney)

    def as_info(self) -> dict[str, int]:
        return {"moved_services": self.services, "moved_wallets": self.money.customers,
                "moved_wallet_amount": self.money.amount}


def handed_over_note(info: dict[str, Any]) -> str:
    """One sentence for the person who removed the representative; empty when there was nothing to hand over."""
    services, amount = int(info.get("moved_services") or 0), int(info.get("moved_wallet_amount") or 0)
    parts = []
    if services:
        parts.append(f"{services:,} سرویس")
    if amount:
        parts.append(f"{amount:,} تومان کیف پول مشتری‌ها")
    if not parts:
        return ""
    settle = "؛ مبلغ کیف پول‌ها را با نماینده تسویه کنید" if amount else ""
    return f"{' و '.join(parts)} به فروشگاه اصلی آمد{settle}"


def with_note(message: str, note: str) -> str:
    """The message with the note behind it, when there is one."""
    return f"{message} — {note}" if note else message


@dataclass(frozen=True, slots=True)
class _Shop:
    """A shop being closed and how its account was before."""

    shop_id: int
    profile_id: int
    admin: str | None


async def _shops_of(session: AsyncSession, profile: ResellerProfile) -> list[_Shop]:
    """The shop and its sub-representatives, the lowest first: they are all removed with it."""
    principal = await session.scalar(select(OrgPrincipal).where(OrgPrincipal.reseller_profile_id == int(profile.id)))
    below: list[ResellerProfile] = []
    if principal is not None:
        below = list(await session.scalars(
            select(ResellerProfile).join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
            .where(OrgPrincipal.parent_id == principal.id, ResellerProfile.id != profile.id)
            .order_by(ResellerProfile.id)
        ))
    return [
        _Shop(int(row.user_id), int(row.id), (row.pg_admin_username or "").strip() or None) for row in (*below, profile)
    ]


async def _assert_nothing_waits(session: AsyncSession, shops: Iterable[_Shop]) -> None:
    for shop in shops:
        held = await session.scalar(
            select(AccountHold.id).where(AccountHold.scope_shop_id == shop.shop_id, AccountHold.status.in_(OPEN_HOLDS))
            .limit(1)
        )
        if held is not None:
            raise ShopNotClosed(HELD_MSG)
        payments, orders = await open_work(session, shop.shop_id)
        if payments:
            raise ShopNotClosed(
                f"{payments:,} پرداخت مشتری‌های این نماینده منتظر تأیید است؛ اول تأیید یا ردشان کنید، بعد حذف کنید."
            )
        if orders:
            raise ShopNotClosed(
                f"{orders:,} سفارش پرداخت‌شدهٔ این نماینده هنوز تحویل نشده است؛ اول تکلیفشان را روشن کنید، بعد حذف کنید."
            )


async def assert_may_close(session: AsyncSession, user_id: int) -> None:
    """Refuse early, before anybody is told that this person is being deleted. Others than representatives pass."""
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(user_id)))
    if profile is not None:
        await _assert_nothing_waits(session, await _shops_of(session, profile))


async def _stop_selling(session: AsyncSession, shops: Iterable[_Shop]) -> None:
    """Close the shops in the bot and remember how they were; a second try keeps the first memory."""
    for shop in shops:
        profile = await session.get(ResellerProfile, shop.profile_id)
        key = f"{CLOSING_KEY}{shop.shop_id}"
        if await session.scalar(select(Setting.id).where(Setting.key == key)) is None:
            session.add(Setting(key=key, value=json.dumps({"is_active": bool(profile.is_active)})))
        profile.is_active = False
    await session.commit()
    await _sync_bots(session, shops)


async def _sync_bots(session: AsyncSession, shops: Iterable[_Shop]) -> None:
    # Deferred: the bot manager imports the handlers, and those import this package.
    from app.services.reseller_bots import sync_reseller_bot_runtime

    for shop in shops:
        profile = await session.get(ResellerProfile, shop.profile_id)
        if profile is None:
            continue
        try:
            await sync_reseller_bot_runtime(profile)
        except Exception:  # noqa: BLE001 - the shop's state is saved; its bot also follows it at the next start
            logger.warning("shop %s: its bot did not follow the closing", shop.shop_id, exc_info=True)


async def _remember_account(session: AsyncSession, shop: _Shop, admin: dict[str, Any]) -> None:
    row = await session.scalar(select(Setting).where(Setting.key == f"{CLOSING_KEY}{shop.shop_id}"))
    saved = json.loads(row.value)
    if "status" not in saved:
        row.value = json.dumps({
            **saved, "admin": shop.admin, "status": admin.get("status"), "data_limit": int(admin.get("data_limit") or 0),
        })
    await session.commit()


async def _open_account(pg: Any, name: str, admin: dict[str, Any]) -> None:
    """A stopped or used-up admin keeps its users off the servers, and they would stay off after the move."""
    limit, used = int(admin.get("data_limit") or 0), int(admin.get("used_traffic") or 0)
    change: dict[str, Any] = {}
    if admin.get("status") != "active":
        change["status"] = "active"
    if limit and used >= limit:
        change |= {"status": "active", "data_limit": 0}
    if change:
        await pg.modify_admin(name, change)


async def _cut_with_the_shop(session: AsyncSession, shop: _Shop) -> list[int]:
    """Panel users that are off only because the shop's time or balance ended."""
    subscription = await session.scalar(
        select(PgAdminSubscription.expiry_disabled_user_ids).where(PgAdminSubscription.pg_username == shop.admin)
    )
    suspended = await session.scalar(
        select(ResellerProfile.billing_suspended_user_ids).where(ResellerProfile.id == shop.profile_id)
    )
    return sorted({*parse_id_list(subscription), *parse_id_list(suspended)})


async def _give_batch(session: AsyncSession, pg: Any, ids: list[int], shop: _Shop, to_admin: str) -> None:
    """The panel first, then the same users here: a stop in between is mended by the next try."""
    await give_users(pg, ids, to_admin)
    await session.execute(
        update(UserService)
        .where(UserService.pg_user_id.in_(ids), UserService.shop_id == shop.shop_id, still_on_panel())
        .values(shop_id=None).execution_options(synchronize_session=False)
    )
    await session.commit()


async def _give_everyone(session: AsyncSession, pg: Any, shop: _Shop, to_admin: str) -> None:
    for _look in range(MAX_LOOKS):
        ids = [int(row["id"]) for row in await users_of_admin(pg, str(shop.admin))]
        if not ids:
            return
        for start in range(0, len(ids), OWNER_BATCH):
            await _give_batch(session, pg, ids[start:start + OWNER_BATCH], shop, to_admin)
    raise ShopNotClosed(STILL_SELLING_MSG)


async def _give_ownerless(session: AsyncSession, pg: Any, shop: _Shop, to_admin: str) -> None:
    """The admin is already gone from the panel: its customers are the services this bot sold."""
    rows = (await session.execute(
        select(UserService.pg_user_id, UserService.pg_username)
        .where(UserService.shop_id == shop.shop_id, UserService.pg_user_id.is_not(None), still_on_panel())
    )).all()
    await session.commit()
    wanted = {int(uid): str(name or "").strip().lower() for uid, name in rows}
    ids = [int(row["id"]) for row in await users_on_panel(pg, wanted) if not row.get("admin")]
    for start in range(0, len(ids), OWNER_BATCH):
        await _give_batch(session, pg, ids[start:start + OWNER_BATCH], shop, to_admin)


async def _move_panel_users(session: AsyncSession, pg: Any, shop: _Shop, to_admin: str) -> None:
    """Every panel user of the shop's admin gets the new owner; the admin is empty and off afterwards."""
    gate, admin = await pg.get_admin_gate(shop.admin)
    if gate == "unreachable":
        raise ShopNotClosed(PANEL_MSG)
    waiting = await _cut_with_the_shop(session, shop)
    await session.commit()
    if admin is None:
        await _give_ownerless(session, pg, shop, to_admin)
    else:
        await _remember_account(session, shop, admin)
        await _open_account(pg, str(shop.admin), admin)
        await _give_everyone(session, pg, shop, to_admin)
        await pg.modify_admin(shop.admin, {"status": "disabled"})
        if await users_of_admin(pg, str(shop.admin)):
            raise ShopNotClosed(STILL_SELLING_MSG)
    if waiting:
        _back, failed, _kept = await bring_users_back(session, pg, waiting)
        await session.commit()
        if failed:
            raise ShopNotClosed(NOT_BACK_ON_MSG)


async def _hand_over(session: AsyncSession, pg: Any, shops: list[_Shop]) -> HandedOver:
    moved = HandedOver()
    to_admin = (await load_creator_ceiling(pg)).username if any(shop.admin for shop in shops) else None
    await session.commit()
    for shop in shops:
        before = await _count_services(session, shop)
        if shop.admin:
            if not to_admin:
                raise ShopNotClosed(PANEL_MSG)
            await _move_panel_users(session, pg, shop, to_admin)
        await drop_unpaid(session, shop.shop_id)
        await move_rows(session, shop.shop_id, None)
        await session.commit()
        money = await move_wallets(session, shop.shop_id, None, reason=f"{WALLET_REASON} #{shop.shop_id}")
        moved.services += before
        moved.money.customers += money.customers
        moved.money.amount += money.amount
        logger.info("shop %s handed over: services=%s wallets=%s amount=%s", shop.shop_id, before, money.customers,
                    money.amount)
    return moved


async def _count_services(session: AsyncSession, shop: _Shop) -> int:
    ids = await session.scalars(select(UserService.id).where(UserService.shop_id == shop.shop_id, still_on_panel()))
    return len(ids.all())


def _forget(shop_ids: Iterable[int]) -> Any:
    return delete(Setting).where(Setting.key.in_([f"{CLOSING_KEY}{shop_id}" for shop_id in shop_ids]))


async def _put_back(session: AsyncSession, pg: Any, shop_id: int) -> None:
    """Give a representative that was not removed its account back; the memory stays when the panel is silent."""
    row = await session.scalar(select(Setting).where(Setting.key == f"{CLOSING_KEY}{shop_id}"))
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    if row is None:
        return
    saved = json.loads(row.value)
    await session.commit()
    if profile is not None and saved.get("admin"):
        try:
            # «limited» is the panel's own word for a used-up limit; it says so again by itself.
            status = "disabled" if saved.get("status") == "disabled" else "active"
            await pg.modify_admin(saved["admin"], {"status": status, "data_limit": saved["data_limit"]})
        except PasarGuardError as exc:
            if exc.status_code != 404:
                raise
    if profile is not None:
        profile.is_active = bool(saved["is_active"])
    await session.execute(_forget([shop_id]))
    await session.commit()
    if profile is not None:
        await _sync_bots(session, [_Shop(shop_id, int(profile.id), None)])


async def _put_all_back(session: AsyncSession, pg: Any, shop_ids: Iterable[int]) -> None:
    for shop_id in shop_ids:
        try:
            await _put_back(session, pg, shop_id)
        except PANEL_ERRORS:
            logger.warning("shop %s: its account was not put back yet; the job tries again", shop_id, exc_info=True)
            await rollback_quiet(session)


async def _close(session: AsyncSession, pg: Any, shops: list[_Shop]) -> HandedOver:
    try:
        await _stop_selling(session, shops)
        # Looked at only now: the closed shops can take no new payment.
        await _assert_nothing_waits(session, shops)
        return await _hand_over(session, pg, shops)
    except (RoleCeilingError, *PANEL_ERRORS) as exc:
        logger.warning("closing shop %s stopped at the panel", shops[-1].shop_id, exc_info=True)
        raise ShopNotClosed(PANEL_MSG) from exc


@asynccontextmanager
async def handed_over(
    session: AsyncSession, profile: ResellerProfile, pg: Any, *, may_remove_admins: Callable[[], Awaitable[None]],
) -> AsyncIterator[HandedOver]:
    """Hand the shop and those below it over, then let the caller remove the representative.

    Raises ``ShopNotClosed`` before the body runs when the shop cannot be handed over. Whatever fails, here or
    in the body, the representative gets its account back. ``may_remove_admins`` raises when the connected panel
    account could not remove the admins afterwards; nothing is touched then.
    """
    if _closing.locked():
        raise ShopNotClosed(BUSY_MSG)
    async with _closing:
        shops = await _shops_of(session, profile)
        if any(shop.admin for shop in shops):
            await may_remove_admins()
        try:
            yield await _close(session, pg, shops)
        except BaseException:
            await rollback_quiet(session)
            await _put_all_back(session, pg, [shop.shop_id for shop in shops])
            raise
        await session.execute(_forget(shop.shop_id for shop in shops))


async def put_back_abandoned(session: AsyncSession, pg: Any) -> int:
    """Closings cut off by a restart: the representatives that still exist get their account back."""
    if _closing.locked():
        return 0
    async with _closing:
        keys = list(await session.scalars(select(Setting.key).where(Setting.key.startswith(CLOSING_KEY, autoescape=True))))
        await session.commit()
        await _put_all_back(session, pg, [int(key.removeprefix(CLOSING_KEY)) for key in keys])
    return len(keys)
