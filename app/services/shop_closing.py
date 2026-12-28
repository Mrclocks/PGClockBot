"""Hand a representative's customers over before the representative is removed.

PasarGuard keeps the users of a deleted admin without an owner, and the bot would lose the customers' wallets
of that shop. So every removal first stops the shop from selling, gives its panel users, customers, services,
open work and wallet balances to the shop that takes over, and only then lets the caller delete the admin.
The main shop takes a representative's customers, with those of its sub-representatives; a sub-representative
that is removed alone gives them to the representative above it (``shop_closing_parent``).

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
from app.services.billing import GB
from app.services.db_safe import rollback_quiet
from app.services.panel_identity import still_on_panel
from app.services.hand_added import HandAdded, PgCapacityUnreadable, read_hand_added
from app.services.panel_ownership import OWNER_BATCH, give_users, users_of_admin, users_on_panel
from app.services.pasarguard import PasarGuardError
from app.services.pg_role_ceiling import RoleCeilingError, load_creator_ceiling
from app.services.representative_limits import push_family_limits
from app.services.shop_access_cut import bring_users_back, parse_id_list
from app.services.shop_closing_errors import CLOSING_KEY, ShopNotClosed
from app.services.shop_closing_parent import (
    ParentPlan,
    Receiver,
    lend_to_parent,
    receiver_of,
    settle_closed,
    settle_kept,
)
from app.services.shop_closing_rows import (
    MovedMoney,
    drop_unpaid,
    move_rows,
    move_wallets,
    open_work,
    waiting_applications,
)

logger = logging.getLogger(__name__)

# Users can appear while the list is moved (the representative works on the panel itself); a few looks are enough.
MAX_LOOKS = 4
PANEL_ERRORS = (PasarGuardError, httpx.HTTPError, asyncio.TimeoutError, PgCapacityUnreadable)
WALLET_REASON = "انتقال موجودی از فروشگاه بسته‌شده"

BUSY_MSG = "حذف یک نمایندگی دیگر در حال انجام است؛ چند لحظهٔ دیگر دوباره بزنید."
HELD_MSG = "این نمایندگی «غیرفعال‌سازی حساب» دارد؛ اول آن را بردارید، بعد حذف کنید."
PANEL_MSG = (
    "پاسارگارد جواب نداد یا اجازه نداد؛ نمایندگی حذف نشد. مشتری‌هایی که منتقل شده‌اند سر جایشان می‌مانند. "
    "چند لحظهٔ دیگر دوباره تلاش کنید تا ادامه پیدا کند."
)
NOT_BACK_ON_MSG = "پاسارگارد روشن شدن چند مشتری را تأیید نکرد؛ نمایندگی حذف نشد. دوباره تلاش کنید."
STILL_SELLING_MSG = "هنگام انتقال، کاربر تازه‌ای در پنل این فروشگاه ساخته شد؛ نمایندگی حذف نشد. دوباره تلاش کنید."

_closing = asyncio.Lock()


@dataclass(slots=True)
class HandedOver:
    """What the shop that took over received, for the owner to settle with the representative."""

    services: int = 0
    money: MovedMoney = field(default_factory=MovedMoney)
    # None is the main shop.
    receiver: Receiver | None = None

    def as_info(self) -> dict[str, Any]:
        return {"moved_services": self.services, "moved_wallets": self.money.customers,
                "moved_wallet_amount": self.money.amount,
                "moved_to_parent": self.receiver.admin if self.receiver else None}


def handed_over_note(info: dict[str, Any], *, to_reader: bool = False) -> str:
    """One sentence for the person who removed the representative; empty when there was nothing to hand over.

    ``to_reader``: the parent itself reads it.
    """
    services, amount = int(info.get("moved_services") or 0), int(info.get("moved_wallet_amount") or 0)
    parts = []
    if services:
        parts.append(f"{services:,} سرویس")
    if amount:
        parts.append(f"{amount:,} تومان کیف پول مشتری‌ها")
    if not parts:
        return ""
    settle = "؛ مبلغ کیف پول‌ها را با او تسویه کنید" if amount else ""
    receiver = "به شما رسید" if to_reader else "به نمایندهٔ بالادستش رسید"
    where = receiver if info.get("moved_to_parent") else "به فروشگاه اصلی آمد"
    return f"{' و '.join(parts)} {where}{settle}"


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
        if applications := await waiting_applications(session, shop.shop_id):
            raise ShopNotClosed(
                f"{applications:,} درخواست زیرمجموعگی یا تمدید هنوز تعیین تکلیف نشده است؛ اول تأیید یا ردشان کنید، بعد حذف کنید."
            )
        payments, orders = await open_work(session, shop.shop_id)
        if payments:
            raise ShopNotClosed(
                f"{payments:,} پرداخت مشتری‌های این فروشگاه منتظر تأیید است؛ اول تأیید یا ردشان کنید، بعد حذف کنید."
            )
        if orders:
            raise ShopNotClosed(
                f"{orders:,} سفارش پرداخت‌شدهٔ این فروشگاه هنوز تحویل نشده است؛ اول تکلیفشان را روشن کنید، بعد حذف کنید."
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


@dataclass(frozen=True, slots=True)
class _Target:
    """Who takes the customers over: a panel admin and its shop (None is the main shop)."""

    admin: str
    shop_id: int | None = None


async def _give_batch(session: AsyncSession, pg: Any, ids: list[int], shop: _Shop, target: _Target) -> None:
    """The panel first, then the same users here: a stop in between is mended by the next try."""
    await give_users(pg, ids, target.admin)
    await session.execute(
        update(UserService)
        .where(UserService.pg_user_id.in_(ids), UserService.shop_id == shop.shop_id, still_on_panel())
        .values(shop_id=target.shop_id).execution_options(synchronize_session=False)
    )
    await session.commit()


async def _give_everyone(session: AsyncSession, pg: Any, shop: _Shop, target: _Target) -> None:
    for _look in range(MAX_LOOKS):
        ids = [int(row["id"]) for row in await users_of_admin(pg, str(shop.admin))]
        if not ids:
            return
        for start in range(0, len(ids), OWNER_BATCH):
            await _give_batch(session, pg, ids[start:start + OWNER_BATCH], shop, target)
    raise ShopNotClosed(STILL_SELLING_MSG)


async def _ownerless_users(session: AsyncSession, pg: Any, shop: _Shop) -> list[dict[str, Any]]:
    """The admin is already gone from the panel: its customers are the services this bot sold."""
    rows = (await session.execute(
        select(UserService.pg_user_id, UserService.pg_username)
        .where(UserService.shop_id == shop.shop_id, UserService.pg_user_id.is_not(None), still_on_panel())
    )).all()
    await session.commit()
    wanted = {int(uid): str(name or "").strip().lower() for uid, name in rows}
    return [row for row in await users_on_panel(pg, wanted) if not row.get("admin")]


async def _save_plan(session: AsyncSession, shop: _Shop, plan: ParentPlan, added: HandAdded) -> None:
    row = await session.scalar(select(Setting).where(Setting.key == f"{CLOSING_KEY}{shop.shop_id}"))
    row.value = json.dumps({
        **json.loads(row.value), "parent": plan.as_saved(), "added": [added.volume_bytes, added.users],
    })


async def _make_room_at_parent(
    session: AsyncSession, pg: Any, shop: _Shop, receiver: Receiver, child: dict[str, Any] | None,
    users: list[dict[str, Any]],
) -> None:
    """The parent gets the volume the users need before the first of them arrives."""
    if not await push_family_limits(session, receiver.admin, pg):
        raise ShopNotClosed(PANEL_MSG)
    added = await read_hand_added(session, pg, receiver.admin)
    plan = await lend_to_parent(
        session, pg, receiver, closed_shop=shop.shop_id, child=child, child_admin=str(shop.admin), users=users,
    )
    await _save_plan(session, shop, plan, added)
    await session.commit()
    if not await push_family_limits(session, receiver.admin, pg, added={receiver.admin: added}):
        raise ShopNotClosed(PANEL_MSG)


async def _move_panel_users(
    session: AsyncSession, pg: Any, shop: _Shop, target: _Target, receiver: Receiver | None
) -> None:
    """Every panel user of the shop's admin gets the new owner; the admin is empty and off afterwards."""
    gate, admin = await pg.get_admin_gate(shop.admin)
    if gate == "unreachable":
        raise ShopNotClosed(PANEL_MSG)
    waiting = await _cut_with_the_shop(session, shop)
    await session.commit()
    if admin is not None:
        await _remember_account(session, shop, admin)
    ownerless = await _ownerless_users(session, pg, shop) if admin is None else []
    if receiver is not None:
        users = ownerless if admin is None else await users_of_admin(pg, str(shop.admin))
        await _make_room_at_parent(session, pg, shop, receiver, admin, users)
    if admin is None:
        ids = [int(row["id"]) for row in ownerless]
        for start in range(0, len(ids), OWNER_BATCH):
            await _give_batch(session, pg, ids[start:start + OWNER_BATCH], shop, target)
    else:
        await _open_account(pg, str(shop.admin), admin)
        await _give_everyone(session, pg, shop, target)
        await pg.modify_admin(shop.admin, {"status": "disabled"})
        if await users_of_admin(pg, str(shop.admin)):
            raise ShopNotClosed(STILL_SELLING_MSG)
    if waiting:
        _back, failed, _kept = await bring_users_back(session, pg, waiting)
        await session.commit()
        if failed:
            raise ShopNotClosed(NOT_BACK_ON_MSG)


async def _target_of(session: AsyncSession, pg: Any, receiver: Receiver | None) -> _Target:
    if receiver is not None:
        return _Target(receiver.admin, receiver.shop_id)
    name = (await load_creator_ceiling(pg)).username
    await session.commit()
    if not name:
        raise ShopNotClosed(PANEL_MSG)
    return _Target(name)


async def _hand_over(session: AsyncSession, pg: Any, shops: list[_Shop], receiver: Receiver | None) -> HandedOver:
    moved = HandedOver(receiver=receiver)
    target = await _target_of(session, pg, receiver) if any(shop.admin for shop in shops) else None
    to_shop = receiver.shop_id if receiver is not None else None
    for shop in shops:
        before = await _count_services(session, shop)
        if shop.admin and target is not None:
            await _move_panel_users(session, pg, shop, target, receiver)
        await drop_unpaid(session, shop.shop_id)
        await move_rows(session, shop.shop_id, to_shop)
        await session.commit()
        money = await move_wallets(session, shop.shop_id, to_shop, reason=f"{WALLET_REASON} #{shop.shop_id}")
        moved.services += before
        moved.money.customers += money.customers
        moved.money.amount += money.amount
        logger.info("shop %s handed over to %s: services=%s wallets=%s amount=%s", shop.shop_id, to_shop or "main",
                    before, money.customers, money.amount)
    return moved


async def _count_services(session: AsyncSession, shop: _Shop) -> int:
    ids = await session.scalars(select(UserService.id).where(UserService.shop_id == shop.shop_id, still_on_panel()))
    return len(ids.all())


def _forget(shop_ids: Iterable[int]) -> Any:
    return delete(Setting).where(Setting.key.in_([f"{CLOSING_KEY}{shop_id}" for shop_id in shop_ids]))


async def _give_account_back(session: AsyncSession, pg: Any, shop_id: int, saved: dict[str, Any]) -> None:
    """The admin's status and limit as they were, less the volume of the users who moved to its parent."""
    name, plan = saved.get("admin"), ParentPlan.read(saved)
    limit = int(saved.get("data_limit") or 0)
    if plan is not None:
        gate, admin = await pg.get_admin_gate(name) if name else ("missing", None)
        if gate == "unreachable":
            raise PasarGuardError("the admin of a closing shop could not be read")
        rest = await users_of_admin(pg, name) if admin is not None else []
        moved_gb = await settle_kept(session, plan, shop_id, child=admin, rest=rest)
        limit = max(int(GB), limit - moved_gb * int(GB)) if limit else 0
        await _save_push(session, shop_id, {**saved, "data_limit": limit})
        await session.commit()
    if not name:
        return
    try:
        # «limited» is the panel's own word for a used-up limit; it says so again by itself.
        status = "disabled" if saved.get("status") == "disabled" else "active"
        await pg.modify_admin(name, {"status": status, "data_limit": limit})
    except PasarGuardError as exc:
        if exc.status_code != 404:
            raise


async def _save_push(session: AsyncSession, shop_id: int, saved: dict[str, Any]) -> None:
    """The volumes are settled here; what is left is to tell the panel the parent's limit."""
    row = await session.scalar(select(Setting).where(Setting.key == f"{CLOSING_KEY}{shop_id}"))
    if row is not None and saved.get("parent"):
        kept = {key: value for key, value in saved.items() if key != "parent"}
        row.value = json.dumps({**kept, "push": saved["parent"]["to_admin"]})


async def _push_parent(session: AsyncSession, pg: Any, saved: dict[str, Any]) -> None:
    name = saved.get("push") or (saved.get("parent") or {}).get("to_admin")
    if name:
        added = HandAdded(*saved.get("added") or (0, 0))
        # A silent panel keeps the row flagged, and the job of the family limits writes it.
        await push_family_limits(session, name, pg, added={name: added})


async def _put_back(session: AsyncSession, pg: Any, shop_id: int) -> None:
    """Give a representative that was not removed its account back; the memory stays when the panel is silent.

    One that was removed only leaves its parent's volume to settle.
    """
    row = await session.scalar(select(Setting).where(Setting.key == f"{CLOSING_KEY}{shop_id}"))
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    if row is None:
        return
    saved = json.loads(row.value)
    plan = ParentPlan.read(saved)
    if profile is not None:
        await session.commit()
        await _give_account_back(session, pg, shop_id, saved)
        profile.is_active = bool(saved["is_active"])
    elif plan is not None:
        await settle_closed(session, plan, shop_id)
        await _save_push(session, shop_id, saved)
    await session.commit()
    await _push_parent(session, pg, saved)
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


async def _close(session: AsyncSession, pg: Any, shops: list[_Shop], receiver: Receiver | None) -> HandedOver:
    try:
        await _stop_selling(session, shops)
        # Looked at only now: the closed shops can take no new payment.
        await _assert_nothing_waits(session, shops)
        return await _hand_over(session, pg, shops, receiver)
    except (RoleCeilingError, *PANEL_ERRORS) as exc:
        logger.warning("closing shop %s stopped at the panel", shops[-1].shop_id, exc_info=True)
        raise ShopNotClosed(PANEL_MSG) from exc


async def _settle_removed(session: AsyncSession, shops: list[_Shop]) -> None:
    """Commits with the removal: a parent gets its share back, and only the panel has to be told afterwards."""
    for shop in shops:
        row = await session.scalar(select(Setting).where(Setting.key == f"{CLOSING_KEY}{shop.shop_id}"))
        saved = json.loads(row.value) if row is not None else {}
        plan = ParentPlan.read(saved)
        if plan is None:
            await session.execute(_forget([shop.shop_id]))
        else:
            await settle_closed(session, plan, shop.shop_id)
            await _save_push(session, shop.shop_id, saved)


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
        shops, receiver = await _shops_of(session, profile), await receiver_of(session, profile)
        if any(shop.admin for shop in shops):
            await may_remove_admins()
        try:
            yield await _close(session, pg, shops, receiver)
        except BaseException:
            await rollback_quiet(session)
            await _put_all_back(session, pg, [shop.shop_id for shop in shops])
            raise
        await _settle_removed(session, shops)


async def put_back_abandoned(session: AsyncSession, pg: Any) -> int:
    """Finish what is left of closings: accounts after a restart in between, and limits the panel must still get.

    The job does it every minute, and whoever committed a removal for a parent does it right away.
    """
    if _closing.locked():
        return 0
    async with _closing:
        keys = list(await session.scalars(select(Setting.key).where(Setting.key.startswith(CLOSING_KEY, autoescape=True))))
        await session.commit()
        await _put_all_back(session, pg, [int(key.removeprefix(CLOSING_KEY)) for key in keys])
    return len(keys)
