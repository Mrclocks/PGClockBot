"""Gift codes and discounts of the shop in the Mini App: the lists, new ones, and turning one off.

The rules are the web panel's (``gift_codes``, ``catalog_discounts``). The phone asks for the fields used every day;
limiting a code to plans or purchase types, and deleting one, stay in the web panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CatalogDiscount, ChargeCode
from app.services.action_reasons import log_reasoned_action_as
from app.services.catalog_discounts import (
    SCOPES,
    DiscountInput,
    create_discount,
    discount_dashboard,
    discount_scope,
    stop_discount,
)
from app.services.catalog_pricing import MAX_PRICE
from app.services.gift_codes import (
    GIFT_CODES_PERMISSION,
    MAX_AMOUNT,
    MAX_EXPIRY_DAYS,
    MAX_USES,
    create_gift_code,
    describe_code,
    gift_code_scope,
    list_gift_codes,
    set_gift_code_active,
    utc,
)
from app.services.miniapp_customers import NotInShop
from app.services.miniapp_staff import MiniStaff
from app.services.miniapp_staff_actor import desk_staff
from app.services.miniapp_store import DISCOUNTS_PERMISSION
from app.services.shop_manual_adjust import parse_request_key, parse_whole_number
from app.services.staff_action_claims import ClaimedAction, run_once
from app.services.staff_audit import actor_from_staff, add_staff_action

CODE_NOT_FOUND = "کد پیدا نشد"
DISCOUNT_NOT_FOUND = "تخفیف پیدا نشد"
CODES_SHOWN = 100
MAX_HOURS = 8760
OFF, RUNNING = "خاموش", "فعال"


def _optional_number(raw: str, *, high: int, label: str) -> int | None:
    return parse_whole_number(raw, low=1, high=high, label=label) if raw.strip() else None


# ---------- gift codes ----------


@dataclass(frozen=True, slots=True)
class NewCode:
    """The window's fields; the numbers are still the typed text and an empty limit is no limit."""

    kind: Literal["wallet", "discount"]
    value: str
    code: str
    max_uses: str
    per_user: str
    days: str
    note: str


def _code_item(row: ChargeCode) -> dict[str, Any]:
    words = describe_code(row)
    state = "" if words["state"] == RUNNING else words["state"]
    return {
        "id": int(row.id), "code": row.code, "kind": row.kind, "amount": int(row.amount or 0), "percent": int(row.percent or 0),
        "cap": int(row.max_discount_toman) if row.max_discount_toman else None, "used": int(row.used_count or 0),
        "max_uses": row.max_uses, "per_user": row.max_uses_per_user, "note": row.note or "", "on": bool(row.is_active),
        "ends_at": utc(row.expires_at).isoformat() if row.expires_at else None, "state": state,
        # Without plan names here a limited code only says that it is limited.
        "limited": bool(row.plan_ids or row.category_ids or row.purchase_types or row.first_purchase_only),
    }


async def codes_page(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    who.require(GIFT_CODES_PERMISSION)
    shop_id = gift_code_scope(await desk_staff(session, who))
    return {"items": [_code_item(row) for row in await list_gift_codes(session, shop_id=shop_id, limit=CODES_SHOWN)]}


def _code_rules(new: NewCode) -> dict[str, Any]:
    days = _optional_number(new.days, high=MAX_EXPIRY_DAYS - 1, label="مدت اعتبار")
    is_money = new.kind == "wallet"
    value = parse_whole_number(new.value, low=1, high=MAX_AMOUNT if is_money else 100, label="مبلغ" if is_money else "درصد")
    return {
        "kind": new.kind, "amount": value if is_money else 0, "percent": 0 if is_money else value,
        "max_uses": _optional_number(new.max_uses, high=MAX_USES, label="سقف کل استفاده"),
        "max_uses_per_user": _optional_number(new.per_user, high=MAX_USES, label="سقف هر نفر"),
        "expires_at": datetime.now(timezone.utc) + timedelta(days=days) if days else None,
    }


async def make_code(session: AsyncSession, who: MiniStaff, new: NewCode, *, request_key: str) -> bool:
    """Make a wallet or discount code; an empty ``code`` gets a random one. False when this window already did."""
    who.require(GIFT_CODES_PERMISSION)
    staff = await desk_staff(session, who)
    shop_id = gift_code_scope(staff)
    rules = _code_rules(new)

    async def create() -> int:
        return int((await create_gift_code(session, code=new.code.strip() or None, note=new.note, reseller_id=shop_id, **rules)).id)

    claim = ClaimedAction("gift_code_create", "gift_code", None, new.note, rules["amount"] or None)
    return await run_once(session, actor_from_staff(staff, shop_id=shop_id), claim, request_key=request_key, work=create)


async def switch_code(session: AsyncSession, who: MiniStaff, code_id: int, *, on: bool) -> None:
    who.require(GIFT_CODES_PERMISSION)
    staff = await desk_staff(session, who)
    shop_id = gift_code_scope(staff)
    # Committed with the change by ``set_gift_code_active``; rolled back when the code is not this shop's.
    if not await _is_own_code(session, code_id, shop_id):
        raise NotInShop(CODE_NOT_FOUND)
    add_staff_action(
        session, actor_from_staff(staff, shop_id=shop_id), action="gift_code_toggle", target_type="gift_code",
        target_id=int(code_id), reason="روشن" if on else OFF,
    )
    await set_gift_code_active(session, int(code_id), shop_id=shop_id, active=on)


async def _is_own_code(session: AsyncSession, code_id: int, shop_id: int | None) -> bool:
    row = await session.get(ChargeCode, int(code_id))
    return row is not None and row.reseller_id == shop_id


# ---------- discounts ----------


@dataclass(frozen=True, slots=True)
class NewDiscount:
    """The window's fields. ``target``: the id of the plan or category when the scope names one."""

    title: str
    kind: Literal["percent", "amount"]
    value: str
    scope: str
    target: int | None
    hours: str
    notify: bool


def _discount_item(row: CatalogDiscount, targets: dict[tuple[str, int], str], now: datetime) -> dict[str, Any]:
    is_over = row.ends_at is not None and utc(row.ends_at) <= now
    is_running = bool(row.is_active) and not is_over
    target = targets.get((row.scope, int(row.plan_id or row.category_id or 0)), "")
    return {
        "id": int(row.id), "title": row.title, "kind": row.reduction_kind, "value": int(row.reduction_value),
        "scope": target or SCOPES.get(row.scope, ""), "ends_at": utc(row.ends_at).isoformat() if row.ends_at else None,
        "on": is_running, "state": "" if is_running else "تمام شده" if is_over else "متوقف شده",
        "created_at": utc(row.created_at).isoformat() if row.created_at else None, "announced": row.campaign_id is not None,
    }


async def discounts_page(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    """The newest discounts with those still running first, and what a new one can be limited to."""
    who.require(DISCOUNTS_PERMISSION)
    board = await discount_dashboard(session, await desk_staff(session, who))
    targets = {("plan", int(plan.id)): plan.name for plan in board.plans}
    targets.update({("category", int(category.id)): category.name for category in board.categories})
    now = datetime.now(timezone.utc)
    items = [_discount_item(row, targets, now) for row in board.discounts]
    return {
        "items": sorted(items, key=lambda item: not item["on"]),
        "scopes": [{"id": key, "label": label} for key, label in SCOPES.items() if _has_target(key, board)],
        "plans": [{"id": int(plan.id), "label": plan.name} for plan in board.plans],
        "categories": [{"id": int(category.id), "label": category.name} for category in board.categories],
    }


def _has_target(scope: str, board: Any) -> bool:
    return bool({"plan": board.plans, "category": board.categories}.get(scope, True))


async def make_discount(session: AsyncSession, who: MiniStaff, new: NewDiscount, *, request_key: str) -> bool:
    """Lower the shop's prices from now, for ``hours`` or for good; False when this window already did."""
    who.require(DISCOUNTS_PERMISSION)
    staff = await desk_staff(session, who)
    shop_id = discount_scope(staff)
    hours = _optional_number(new.hours, high=MAX_HOURS, label="مدت تخفیف")
    percent = new.kind == "percent"
    data = DiscountInput(
        title=new.title.strip(), scope=new.scope, mode="temporary" if hours else "permanent", reduction_kind=new.kind,
        reduction_value=parse_whole_number(new.value, low=1, high=100 if percent else MAX_PRICE, label="درصد" if percent else "مبلغ"),
        duration_hours=hours, plan_id=new.target if new.scope == "plan" else None,
        category_id=new.target if new.scope == "category" else None, notify=new.notify,
        request_key=parse_request_key(request_key),
    )

    async def create() -> int:
        return int((await create_discount(session, staff, data)).id)

    return await run_once(
        session, actor_from_staff(staff, shop_id=shop_id), ClaimedAction("discount_create", "discount", None, data.title),
        request_key=request_key, work=create,
    )


async def end_discount(session: AsyncSession, who: MiniStaff, discount_id: int) -> bool:
    """Put the prices back now; False when the discount had already ended."""
    who.require(DISCOUNTS_PERMISSION)
    staff = await desk_staff(session, who)
    shop_id = discount_scope(staff)
    row = await session.get(CatalogDiscount, int(discount_id))
    if row is None or row.reseller_id != shop_id:
        raise NotInShop(DISCOUNT_NOT_FOUND)
    title, was_on = row.title, bool(row.is_active)
    await stop_discount(session, staff, int(discount_id))
    if was_on:
        await log_reasoned_action_as(
            session, actor_from_staff(staff, shop_id=shop_id), action="discount_stop", target_type="discount",
            target_id=int(discount_id), reason=title,
        )
    return was_on
