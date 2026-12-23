"""The changes the assistant may prepare, and how each one is applied once a person confirmed it.

``prepare_*`` runs for the model: it checks the request and describes the change, and writes nothing.
``apply_change`` runs for the person's tap, with the arguments that were shown. Both check the shop's own
records again, use the services the panel's pages use, and write the staff log. A ``ValueError`` means
nothing changed; any other error leaves the outcome open, and the caller never repeats it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Plan, UserService
from app.py_compat import StrEnum
from app.services.account_hold_guard import UNBLOCK_REFUSAL, customer_hold_open
from app.services.action_reasons import clean_reason, log_reasoned_action
from app.services.assistant_catalog_queries import plan_facts
from app.services.assistant_queries import ToolScope, load_customer, person_name
from app.services.assistant_setting_catalog import SettingInfo, SettingKind, load_values, parse_value, setting_named, value_label
from app.services.bot_user_admin import (
    MAX_ADMIN_WALLET_CREDIT, MIN_ADMIN_WALLET_ADJUST, admin_adjust_user_wallet, admin_extend_service, get_owned_service,
)
from app.services.custom_plans import exclude_custom_order_plans
from app.services.customer_action_notices import NoticeTarget, notify_customers
from app.services.formatting import format_toman
from app.services.gateway_enable_checks import GATEWAY_ENABLE_CHECKS
from app.services.manual_adjust_notices import schedule_wallet_notice
from app.services.notifications import actor_label_from_staff, notify_account_edit
from app.services.numbers import to_fa_digits
from app.services.plan_basic_fields import set_basic_field
from app.services.plans_catalog import apply_catalog_owner_filter, plan_belongs_to_staff
from app.services.quick_switches import SWITCH_OFF_ACTION, SWITCH_ON_ACTION, SWITCH_TARGET, apply_switch
from app.services.reseller_wallet import load_reseller_profile
from app.services.service_adjust_lock import service_adjust_lock
from app.services.service_hold_guard import open_hold
from app.services.service_holds import hold_service, release_service
from app.services.service_scope import shop_services_clause
from app.services.staff_audit import actor_from_staff, add_staff_action
from app.services.users import is_protected_admin, on, set_setting
from app.services.wallet import get_wallet_balance

SETTING_CHANGE_ACTION = "setting_change"
PLAN_EDIT_ACTION = "plan_edit"
DEFAULT_REASON = "به درخواست مدیر"
NOT_ALLOWED = "این کار از اینجا انجام نمی‌شود."
STALE = "از وقتی این پیشنهاد آماده شد مقدارش عوض شده است؛ دوباره بخواهید."
SAME_VALUE = "همین حالا هم همین است و تغییری لازم ندارد."
PLAN_NOT_FOUND = "پلنی با این شناسه در این فروشگاه نیست؛ اول با find_plans پیدا کن."
SERVICE_NOT_FOUND = "سرویسی با این شناسه در این فروشگاه نیست؛ اول با find_services پیدا کن."
TRIAL_SWITCH_ELSEWHERE = "پلن تست با تنظیم «اکانت تست» روشن و خاموش می‌شود."
NOTHING_TO_CHANGE = "days or gb is needed"
RESELLER_WALLET = "این شخص نماینده است؛ کیف پولش از صفحهٔ خود نماینده تغییر می‌کند."
PROTECTED_CUSTOMER = "مسدود کردن مدیر مجاز نیست."
NOT_ENOUGH_BALANCE = "موجودی کیف پول کمتر از این مبلغ است."

PLAN_FIELDS: dict[str, str] = {"price": "قیمت", "name": "نام", "days": "مدت", "gb": "حجم", "active": "وضعیت فروش"}
_UNLIMITED_WORDS = frozenset({"نامحدود", "unlimited"})


class ChangeKind(StrEnum):
    SETTING = "setting"
    PLAN = "plan"
    QUOTA = "quota"
    SERVICE = "service"
    WALLET = "wallet"
    BLOCK = "block"


@dataclass(frozen=True, slots=True)
class Change:
    """A checked change waiting for a tap: ``title`` and ``details`` are what the person confirms."""

    kind: ChangeKind
    arguments: dict[str, Any]
    title: str
    details: str = ""


@dataclass(frozen=True, slots=True)
class ChangeContext:
    """Who confirmed, and the stored change's id, which keeps a money movement from happening twice."""

    staff: dict[str, Any]
    action_id: int


def _staff_of(scope: ToolScope) -> dict[str, Any]:
    if scope.staff is None or scope.shop_id is not None:
        raise ValueError(NOT_ALLOWED)
    return scope.staff


def _platform_scope(ctx: ChangeContext) -> ToolScope:
    return ToolScope(shop_id=None, find_places=lambda _query: [], staff=ctx.staff)


def _arrow(before: str, after: str) -> str:
    return f"از {before} به {after}"


# --- settings ---

async def prepare_setting(session: AsyncSession, scope: ToolScope, *, setting: str, value: str) -> Change:
    _staff_of(scope)
    info = setting_named(setting)
    after = parse_value(info, value)
    before = (await load_values(session, [info]))[info.key]
    if value_label(info, before) == value_label(info, after):
        raise ValueError(SAME_VALUE)
    return Change(
        ChangeKind.SETTING, {"key": info.key, "before": before, "after": after},
        info.title, _arrow(value_label(info, before), value_label(info, after)),
    )


async def _switch_refusal(session: AsyncSession, info: SettingInfo, after: str) -> str | None:
    check = GATEWAY_ENABLE_CHECKS.get(info.key)
    return await check(session, {info.key: "1"}, reseller_id=None) if check and on(after) else None


async def _apply_setting(session: AsyncSession, ctx: ChangeContext, args: dict[str, Any]) -> str:
    info, after = setting_named(args["key"]), parse_value(setting_named(args["key"]), args["after"])
    if (await load_values(session, [info]))[info.key] != args["before"]:
        raise ValueError(STALE)
    refusal = await _switch_refusal(session, info, after)
    if refusal:
        raise ValueError(refusal)
    is_switch = info.kind is SettingKind.SWITCH
    if is_switch:
        action, reason = SWITCH_ON_ACTION if on(after) else SWITCH_OFF_ACTION, info.key
    else:
        action, reason = SETTING_CHANGE_ACTION, f"{info.label}: {_arrow(args['before'] or '-', after)}"
    # Added before the save, whose commit writes the record together with the value.
    add_staff_action(
        session, actor_from_staff(ctx.staff, shop_id=None), action=action, target_type=SWITCH_TARGET, target_id=None,
        reason=reason,
    )
    if is_switch:
        await apply_switch(session, key=info.key, enabled=on(after), shop_id=None)
    else:
        await set_setting(session, info.key, after)
    return f"«{info.title}» حالا {value_label(info, after)} است."


# --- plans ---

async def _load_plan(session: AsyncSession, staff: dict[str, Any], plan_id: int, *, lock: bool = False) -> Plan:
    query = exclude_custom_order_plans(apply_catalog_owner_filter(select(Plan).where(Plan.id == plan_id), staff))
    plan = await session.scalar(query.with_for_update() if lock else query)
    if plan is None or not plan_belongs_to_staff(plan, staff):
        raise ValueError(PLAN_NOT_FOUND)
    return plan


async def _set_plan_field(session: AsyncSession, plan: Plan, field: str, value: str, staff: dict[str, Any]) -> None:
    if field != "active":
        text = "0" if value.strip().casefold() in _UNLIMITED_WORDS else value
        await set_basic_field(session, plan, field, text, staff=staff)
        return
    if plan.is_trial:
        raise ValueError(TRIAL_SWITCH_ELSEWHERE)
    if value not in ("on", "off"):
        raise ValueError("value: allowed values for active: on, off")
    plan.is_active = value == "on"


async def prepare_plan(session: AsyncSession, scope: ToolScope, *, plan_id: int, field: str, value: str) -> Change:
    staff = _staff_of(scope)
    plan = await _load_plan(session, staff, plan_id)
    name, before = plan.name, plan_facts(plan)[field]
    await _set_plan_field(session, plan, field, value, staff)
    after = plan_facts(plan)[field]
    # Only the new value's text was needed: nothing of this is written.
    await session.rollback()
    if before == after:
        raise ValueError(SAME_VALUE)
    return Change(
        ChangeKind.PLAN, {"plan_id": plan_id, "field": field, "value": value, "before": before},
        f"پلن «{name}»", f"{PLAN_FIELDS[field]}: {_arrow(before, after)}",
    )


async def _apply_plan(session: AsyncSession, ctx: ChangeContext, args: dict[str, Any]) -> str:
    field = args["field"]
    plan = await _load_plan(session, ctx.staff, int(args["plan_id"]), lock=True)
    if plan_facts(plan)[field] != args["before"]:
        raise ValueError(STALE)
    await _set_plan_field(session, plan, field, args["value"], ctx.staff)
    after = plan_facts(plan)[field]
    add_staff_action(
        session, actor_from_staff(ctx.staff, shop_id=None), action=PLAN_EDIT_ACTION, target_type="plan",
        target_id=int(plan.id), reason=f"{PLAN_FIELDS[field]}: {_arrow(args['before'], after)}",
    )
    name = plan.name
    await session.commit()
    return f"{PLAN_FIELDS[field]} پلن «{name}» حالا {after} است."


# --- services ---

async def _load_service(session: AsyncSession, service_id: int) -> tuple[UserService, BotUser]:
    row = (await session.execute(
        select(UserService, BotUser).join(BotUser, BotUser.id == UserService.bot_user_id)
        .where(UserService.id == service_id, shop_services_clause(None), UserService.is_cancelled.is_(False))
    )).one_or_none()
    if row is None:
        raise ValueError(SERVICE_NOT_FOUND)
    return row[0], row[1]


def _quota_text(days: int, gb: int) -> str:
    parts = [f"{to_fa_digits(abs(days))} روز"] if days else []
    if gb:
        parts.append(f"{to_fa_digits(abs(gb))} گیگ")
    return f"{' و '.join(parts)} {'بیشتر' if (days or gb) > 0 else 'کمتر'}"


async def prepare_quota(
    session: AsyncSession, scope: ToolScope, *, service_id: int, direction: str, days: int, gb: int, reason: str
) -> Change:
    _staff_of(scope)
    if not days and not gb:
        raise ValueError(NOTHING_TO_CHANGE)
    service, owner = await _load_service(session, service_id)
    sign, why = 1 if direction == "add" else -1, clean_reason(reason or DEFAULT_REASON)
    return Change(
        ChangeKind.QUOTA, {"service_id": service_id, "days": sign * days, "gb": sign * gb, "reason": why},
        f"سرویس «{service.pg_username}»", f"{person_name(owner)}، {_quota_text(sign * days, sign * gb)}، علت: {why}",
    )


async def _apply_quota(session: AsyncSession, ctx: ChangeContext, args: dict[str, Any]) -> str:
    found, owner = await _load_service(session, int(args["service_id"]))
    service = await get_owned_service(session, bot_user_id=int(owner.id), service_id=int(found.id), shop_id=None)
    name, reason = service.pg_username or "", args["reason"]
    notice = NoticeTarget(int(owner.id), int(owner.telegram_id or 0), service.shop_id, name)
    async with service_adjust_lock(int(args["service_id"])):
        await admin_extend_service(session, service, extra_days=args["days"], extra_gb=args["gb"], staff=ctx.staff)
    await log_reasoned_action(
        session, ctx.staff, action="service_extend", target_type="service", target_id=int(args["service_id"]), reason=reason
    )
    await notify_customers(session, [notice], action="service_extend", reason=reason)
    return f"ماندهٔ سرویس «{name}» {_quota_text(args['days'], args['gb'])} شد."


async def prepare_service(session: AsyncSession, scope: ToolScope, *, service_id: int, state: str, reason: str) -> Change:
    _staff_of(scope)
    service, owner = await _load_service(session, service_id)
    held = await open_hold(session, service_id) is not None
    if held == (state == "off"):
        raise ValueError(SAME_VALUE)
    why = clean_reason(reason or DEFAULT_REASON)
    what = f"غیرفعال می‌شود و زمانش حفظ می‌ماند، علت: {why}" if state == "off" else "دوباره فعال می‌شود"
    return Change(
        ChangeKind.SERVICE, {"service_id": service_id, "state": state, "reason": why},
        f"سرویس «{service.pg_username}»", f"{person_name(owner)}، {what}",
    )


async def _apply_service(session: AsyncSession, ctx: ChangeContext, args: dict[str, Any]) -> str:
    service, _owner = await _load_service(session, int(args["service_id"]))
    name = service.pg_username
    if args["state"] == "off":
        await hold_service(session, ctx.staff, int(args["service_id"]), args["reason"])
        return f"سرویس «{name}» غیرفعال شد و زمان باقی‌مانده‌اش حفظ می‌ماند."
    await release_service(session, ctx.staff, int(args["service_id"]))
    return f"سرویس «{name}» دوباره فعال می‌شود."


# --- customers ---

async def _wallet_customer(session: AsyncSession, scope: ToolScope, customer_id: int) -> BotUser:
    user = await load_customer(session, scope, customer_id)
    if await load_reseller_profile(session, customer_id) is not None:
        raise ValueError(RESELLER_WALLET)
    return user


async def prepare_wallet(
    session: AsyncSession, scope: ToolScope, *, customer_id: int, direction: str, amount: int, reason: str
) -> Change:
    _staff_of(scope)
    user = await _wallet_customer(session, scope, customer_id)
    if not MIN_ADMIN_WALLET_ADJUST <= amount <= MAX_ADMIN_WALLET_CREDIT:
        raise ValueError(f"amount: {MIN_ADMIN_WALLET_ADJUST} to {MAX_ADMIN_WALLET_CREDIT} toman")
    balance = int(await get_wallet_balance(session, customer_id, shop_id=None))
    if direction == "debit" and balance < amount:
        raise ValueError(NOT_ENOUGH_BALANCE)
    why = clean_reason(reason or DEFAULT_REASON)
    what = "شارژ" if direction == "credit" else "کسر"
    return Change(
        ChangeKind.WALLET, {"customer_id": customer_id, "direction": direction, "amount": amount, "reason": why},
        f"کیف پول {person_name(user)}",
        f"{what} {to_fa_digits(format_toman(amount))}، موجودی الان {to_fa_digits(format_toman(balance))}، علت: {why}",
    )


async def _apply_wallet(session: AsyncSession, ctx: ChangeContext, args: dict[str, Any]) -> str:
    user = await _wallet_customer(session, _platform_scope(ctx), int(args["customer_id"]))
    name, user_id, mode, amount = person_name(user), int(user.id), args["direction"], int(args["amount"])
    change = await admin_adjust_user_wallet(
        session, user, amount, mode=mode, actor=actor_label_from_staff(ctx.staff) or "", note=args["reason"],
        request_key=f"assistant-{ctx.action_id}",
    )
    schedule_wallet_notice(
        user_id=user_id, mode=mode, amount=amount, balance=change.balance_after, shop_id=None, replayed=change.replayed
    )
    await log_reasoned_action(
        session, ctx.staff, action=f"wallet_{mode}", target_type="customer", target_id=user_id, reason=args["reason"],
        amount=amount,
    )
    what = "شارژ شد" if mode == "credit" else "کم شد"
    return (
        f"کیف پول {name} {to_fa_digits(format_toman(amount))} {what}؛ "
        f"موجودی: {to_fa_digits(format_toman(change.balance_after))}."
    )


async def _assert_block(session: AsyncSession, user: BotUser, *, block: bool) -> None:
    if is_protected_admin(user):
        raise ValueError(PROTECTED_CUSTOMER)
    if bool(user.is_blocked) == block:
        raise ValueError(SAME_VALUE)
    if not block and await customer_hold_open(session, int(user.id), None):
        raise ValueError(UNBLOCK_REFUSAL)


async def prepare_block(session: AsyncSession, scope: ToolScope, *, customer_id: int, state: str, reason: str) -> Change:
    _staff_of(scope)
    user = await load_customer(session, scope, customer_id)
    await _assert_block(session, user, block=state == "blocked")
    why = clean_reason(reason or DEFAULT_REASON)
    what = "مسدود می‌شود" if state == "blocked" else "از مسدودی درمی‌آید"
    return Change(
        ChangeKind.BLOCK, {"customer_id": customer_id, "state": state, "reason": why},
        f"مشتری {person_name(user)}", f"{what}، علت: {why}",
    )


async def _apply_block(session: AsyncSession, ctx: ChangeContext, args: dict[str, Any]) -> str:
    block = args["state"] == "blocked"
    user = await load_customer(session, _platform_scope(ctx), int(args["customer_id"]))
    await _assert_block(session, user, block=block)
    changed = await session.execute(
        update(BotUser).where(BotUser.id == int(user.id), BotUser.is_blocked.is_(not block)).values(is_blocked=block)
    )
    if changed.rowcount != 1:
        raise ValueError(STALE)
    add_staff_action(
        session, actor_from_staff(ctx.staff, shop_id=None), action="customer_block" if block else "customer_unblock",
        target_type="customer", target_id=int(user.id), reason=args["reason"],
    )
    await session.commit()
    await session.refresh(user)
    name = person_name(user)
    await notify_account_edit(
        session, user=user, event="block" if block else "unblock", reason=args["reason"],
        actor=actor_label_from_staff(ctx.staff),
    )
    return f"{name} مسدود شد." if block else f"{name} دیگر مسدود نیست."


_APPLY: dict[ChangeKind, Callable[[AsyncSession, ChangeContext, dict[str, Any]], Awaitable[str]]] = {
    ChangeKind.SETTING: _apply_setting, ChangeKind.PLAN: _apply_plan, ChangeKind.QUOTA: _apply_quota,
    ChangeKind.SERVICE: _apply_service, ChangeKind.WALLET: _apply_wallet, ChangeKind.BLOCK: _apply_block,
}


async def apply_change(session: AsyncSession, scope: ToolScope, *, kind: str, arguments: dict[str, Any], action_id: int) -> str:
    """Apply a confirmed change and return a sentence about its result."""
    return await _APPLY[ChangeKind(kind)](session, ChangeContext(_staff_of(scope), action_id), arguments)
