"""One customer's VPN service in the Mini App of the shop that sold it: see it, renew it, change what is left, turn it off.

A service is always looked up inside the staff member's own shop. Every change runs once per request key
(``staff_action_claims``), needs a reason that the customer is told, and is made by the services of the web panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Plan, UserService
from app.services.action_reasons import clean_reason
from app.services.adjust_mode import signed_adjustment
from app.services.bot_user_admin import (
    admin_extend_service,
    admin_provision_service,
    customer_service_actions,
    get_owned_service,
    service_snapshot,
)
from app.services.customer_action_notices import NoticeTarget, notify_customers
from app.services.formatting import customer_name
from app.services.miniapp_customers import SERVICES_PERMISSION, NotInShop, scoped_customer
from app.services.miniapp_staff import MiniStaff
from app.services.miniapp_staff_actor import desk_staff, panel_staff
from app.services.notifications import actor_label_from_staff
from app.services.numbers import parse_float, parse_int
from app.services.plans_catalog import get_owned_plan, list_catalog_plans
from app.services.service_hold_access import may_hold_services
from app.services.service_holds import hold_service, release_service, staff_hold_rows
from app.services.staff_action_claims import ClaimedAction, run_once
from app.services.staff_audit import actor_from_staff
from app.services.staff_plan_change import PlanChoice, StaffChangeView, change_customer_plan, staff_change_view
from app.services.users_quick import can_quick_renew, quick_renew_user

SERVICE_NOT_FOUND = "سرویس پیدا نشد"
PLAN_NOT_FOUND = "پلن پیدا نشد"
NO_RENEW_RIGHT = "نقش پاسارگارد شما اجازهٔ تغییر سرویس را ندارد"
BAD_CHANGE = "روز یا گیگ را درست وارد کنید"


@dataclass(frozen=True, slots=True)
class ServiceView:
    """The service, what the panel said about it just now (None: no answer) and what the viewer may do."""

    service: UserService
    info: dict[str, Any] | None
    details: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ServiceChange:
    """What the window was asked to do; the numbers are still the typed text."""

    mode: str
    days: str
    gigabytes: str


async def shop_service(session: AsyncSession, who: MiniStaff, staff: dict, service_id: int) -> tuple[UserService, BotUser]:
    """The service when this staff member's shop sold it, with its customer; ``NotInShop`` otherwise."""
    who.require(SERVICES_PERMISSION)
    found = await session.get(UserService, int(service_id))
    if found is None:
        raise NotInShop(SERVICE_NOT_FOUND)
    try:
        service = await get_owned_service(
            session, bot_user_id=int(found.bot_user_id), service_id=int(service_id), shop_id=who.shop_id
        )
    except ValueError:
        raise NotInShop(SERVICE_NOT_FOUND) from None
    return service, await scoped_customer(session, staff, int(service.bot_user_id))


async def service_view(session: AsyncSession, who: MiniStaff, service_id: int) -> ServiceView:
    """The service with its live usage; while the panel is silent the stored row is still shown."""
    staff = await panel_staff(session, who)
    service, customer = await shop_service(session, who, staff, service_id)
    snapshot = await service_snapshot(session, service)
    hold = (await staff_hold_rows(session, staff, [int(service.id)])).get(int(service.id))
    may_update = bool(customer_service_actions(staff).get("update"))
    may_hold = may_hold_services(staff)
    is_live = not service.is_cancelled and bool(service.pg_user_id)
    plan = service.plan
    details = {
        "plan_name": plan.name if plan is not None else "", "plan_days": int(plan.duration_days or 0) if plan else 0,
        "customer": {"id": int(customer.id), "name": customer_name(customer)},
        "hold": {"label": hold.label, "reason": hold.reason} if hold else None,
        "rights": {
            "renew": may_update and is_live and hold is None and can_quick_renew(service),
            "change": may_update and is_live and hold is None,
            "plan": may_update and is_live and hold is None and (service.remark or "").strip() != "linked",
            "hold": may_hold and is_live and hold is None,
            "release": bool(hold and hold.releasable),
        },
    }
    return ServiceView(service, snapshot.pg, details)


def _assert_may_update(staff: dict) -> None:
    if not customer_service_actions(staff).get("update"):
        raise PermissionError(NO_RENEW_RIGHT)


def _notice(customer: BotUser, service: UserService) -> NoticeTarget:
    return NoticeTarget(
        int(customer.id), int(customer.telegram_id or 0), service.shop_id, service.pg_username or "", int(service.id)
    )


async def renew_service(session: AsyncSession, who: MiniStaff, service_id: int, *, reason: str, request_key: str) -> bool:
    """Start a new period of the service's own plan from now; False when this window already did."""
    staff = await panel_staff(session, who)
    service, customer = await shop_service(session, who, staff, service_id)
    _assert_may_update(staff)
    why = clean_reason(reason)
    target = _notice(customer, service)

    async def renew() -> None:
        await quick_renew_user(session, customer, service_id=int(service_id), staff=staff, shop_id=who.shop_id)
        await session.commit()

    done = await run_once(
        session, actor_from_staff(staff, shop_id=who.shop_id),
        ClaimedAction("service_renew", "service", int(service_id), why), request_key=request_key, work=renew,
    )
    if done:
        await notify_customers(session, [target], action="service_renew", reason=why)
    return done


def _signed(change: ServiceChange) -> tuple[int, float]:
    try:
        days, gigabytes = parse_int(change.days or "0"), parse_float(change.gigabytes or "0")
    except ValueError:
        raise ValueError(BAD_CHANGE) from None
    # An empty mode would mean «already signed» to the older web form; here a direction is always chosen.
    return signed_adjustment(change.mode or "none", days=days, gb=gigabytes)


async def change_service(
    session: AsyncSession, who: MiniStaff, service_id: int, change: ServiceChange, *, reason: str, request_key: str
) -> bool:
    """Add to or take from the days and gigabytes that are left; False when this window already did."""
    days, gigabytes = _signed(change)
    staff = await panel_staff(session, who)
    service, customer = await shop_service(session, who, staff, service_id)
    _assert_may_update(staff)
    why = clean_reason(reason)
    target = _notice(customer, service)

    async def extend() -> None:
        await admin_extend_service(session, service, extra_days=days, extra_gb=gigabytes, staff=staff)

    done = await run_once(
        session, actor_from_staff(staff, shop_id=who.shop_id),
        ClaimedAction("service_extend", "service", int(service_id), why), request_key=request_key, work=extend,
    )
    if done:
        await notify_customers(session, [target], action="service_extend", reason=why)
    return done


async def service_plans(session: AsyncSession, who: MiniStaff, service_id: int) -> StaffChangeView:
    """The plans this service can move to, with the ways and the payments this staff member may choose."""
    staff = await panel_staff(session, who)
    service, customer = await shop_service(session, who, staff, service_id)
    return await staff_change_view(session, staff, customer=customer, service=service, shop_id=who.shop_id)


async def change_plan(session: AsyncSession, who: MiniStaff, service_id: int, choice: PlanChoice, *, reason: str) -> str:
    """Move the service to another plan; returns what was done, the same sentence as the web panel's."""
    staff = await panel_staff(session, who)
    service, customer = await shop_service(session, who, staff, service_id)
    return await change_customer_plan(
        session, staff, customer=customer, service=service, shop_id=who.shop_id, choice=choice, reason=reason,
    )


async def switch_service(session: AsyncSession, who: MiniStaff, service_id: int, *, on: bool, reason: str) -> None:
    """Turn the service off keeping its time, or on again; the open hold itself keeps it from happening twice."""
    staff = await desk_staff(session, who)
    service, _customer = await shop_service(session, who, staff, service_id)
    if on:
        await release_service(session, staff, int(service.id))
    else:
        await hold_service(session, staff, int(service.id), reason)


async def assignable_plans(session: AsyncSession, who: MiniStaff) -> list[dict[str, Any]]:
    """The active plans of this shop a service can be made from by hand."""
    who.require(SERVICES_PERMISSION)
    staff = await desk_staff(session, who)
    return [
        {
            "id": int(plan.id), "name": plan.name, "price": int(plan.price or 0), "days": int(plan.duration_days or 0),
            "gigabytes": float(plan.data_limit_gb) if plan.data_limit_gb else None,
        }
        for plan in await list_catalog_plans(session, staff, include_trial=False)
        if plan.is_active
    ]


async def assign_service(session: AsyncSession, who: MiniStaff, customer_id: int, *, plan_id: int, request_key: str) -> bool:
    """Make a service of one of the shop's plans for the customer, without an order; False when already made."""
    who.require(SERVICES_PERMISSION)
    staff = await panel_staff(session, who)
    customer = await scoped_customer(session, staff, customer_id)
    plan: Plan | None = await get_owned_plan(session, int(plan_id), staff)
    if plan is None or not plan.is_active or plan.is_trial:
        raise ValueError(PLAN_NOT_FOUND)
    label = actor_label_from_staff(staff)

    async def provision() -> None:
        await admin_provision_service(session, customer, plan, shop_id=who.shop_id, staff=staff, actor=label)

    return await run_once(
        session, actor_from_staff(staff, shop_id=who.shop_id),
        ClaimedAction("plan_assign", "customer", int(customer.id), plan.name), request_key=request_key,
        work=provision,
    )
