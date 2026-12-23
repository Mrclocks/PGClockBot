"""The assistant's read-only searches outside customers and money: plans, settings, resellers, best sellers and PasarGuard.

Same rules as ``assistant_queries``: bounded, scoped to one shop, plain values for the model and cards for the
person. Only ``panel_status`` leaves the server, through the panel client's own short cache and a time limit.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import httpx
from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import py_compat
from app.db.models import BotUser, Order, OrderStatus, Plan, PlanCategory, ResellerProfile
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_queries import ROWS_MAX, Found, ToolScope, card_toman, count_rows, period_clause, person_name
from app.services.assistant_setting_catalog import (
    SETTINGS, SettingInfo, SettingKind, allowed_values, load_values, search_settings, value_label,
)
from app.services.custom_plans import exclude_custom_order_plans
from app.services.formatting import format_plan_duration_days, format_toman
from app.services.list_query import fold_search_text, ilike_pattern
from app.services.node_status import node_status_kind, summarize_node_kinds
from app.services.numbers import to_fa_digits
from app.services.pasarguard import PasarGuardError, get_pg
from app.services.pg_overview_view import owner_user_counts
from app.services.pg_read_cache import NODE_LIST_MAX_AGE_SEC, SYSTEM_SUMMARY_MAX_AGE_SEC
from app.services.user_search import folded_column
from app.services.users import on

logger = logging.getLogger(__name__)

PLAN_ROWS_MAX = 30
PANEL_SECONDS = 10
PANEL_SILENT = "پاسارگارد الان جواب نداد."
NEEDS_QUERY = "query is needed, or state on/off to list every switch"
OWNER_ONLY = "این اطلاعات فقط برای مالک پنل است."


def _volume(gb: float | None) -> str:
    return "نامحدود" if not gb else f"{gb:g} گیگ"


def plan_facts(plan: Plan) -> dict[str, str]:
    """One plan's editable facts as Persian text, by the field names the assistant uses."""
    facts = {
        "name": plan.name, "price": format_toman(int(plan.price or 0)).strip("\u200f"),
        "days": format_plan_duration_days(plan.duration_days), "gb": _volume(plan.data_limit_gb),
        "active": "فعال" if plan.is_active else "خاموش",
    }
    return {name: value if name == "name" else to_fa_digits(value) for name, value in facts.items()}


def _plan_card(plan: Plan) -> Card:
    facts = plan_facts(plan)
    return Card(
        CardKind.PLAN, plan.name, f"{facts['price']}، {facts['days']}، {facts['gb']}",
        "تست" if plan.is_trial else "" if plan.is_active else "خاموش", int(plan.id),
    )


def _plans(scope: ToolScope) -> Select:
    owner = Plan.owner_reseller_id.is_(None) if scope.shop_id is None else Plan.owner_reseller_id == int(scope.shop_id)
    return exclude_custom_order_plans(select(Plan).where(owner))


async def find_plans(session: AsyncSession, scope: ToolScope, *, query: str, state: str) -> Found:
    rows = _plans(scope)
    if state != "any":
        rows = rows.where(Plan.is_active.is_(state == "active"))
    if query:
        rows = rows.where(folded_column(Plan.name).like(ilike_pattern(fold_search_text(query)), escape="\\"))
    ordered = rows.order_by(Plan.is_trial, Plan.is_active.desc(), Plan.sort_order, Plan.id).limit(PLAN_ROWS_MAX)
    plans = list(await session.scalars(ordered))
    categories = dict((await session.execute(
        select(PlanCategory.id, PlanCategory.name).where(PlanCategory.id.in_({p.category_id for p in plans if p.category_id}))
    )).all())
    data = [{
        "plan_id": int(p.id), **plan_facts(p), "price_toman": int(p.price or 0), "trial": bool(p.is_trial),
        "category": categories.get(p.category_id, ""),
    } for p in plans]
    total = await count_rows(session, rows.with_only_columns(Plan.id))
    return Found({"total": total, "plans": data}, tuple(_plan_card(p) for p in plans[:ROWS_MAX]))


def _setting_place(scope: ToolScope, info: SettingInfo) -> str:
    """Where the viewer's own menu has this setting; empty when their search does not know it."""
    for name in (info.label, info.group):
        places = scope.find_places(name)
        if places:
            return places[0].target
    return ""


async def _switches(session: AsyncSession, state: str) -> Found:
    """Every switch that is on (or off), by name."""
    if state not in ("on", "off"):
        raise ValueError(NEEDS_QUERY)
    switches = [info for info in SETTINGS.values() if info.kind is SettingKind.SWITCH]
    values = await load_values(session, switches)
    names = [info.title for info in switches if on(values.get(info.key)) == (state == "on")]
    return Found({"total": len(names), "settings": names})


async def find_settings(session: AsyncSession, scope: ToolScope, *, query: str, state: str) -> Found:
    if scope.shop_id is not None:
        raise ValueError(OWNER_ONLY)
    if not query:
        return await _switches(session, state)
    matches = search_settings(query)
    infos = matches[:ROWS_MAX]
    values = await load_values(session, infos)
    data, cards = [], []
    for info in infos:
        value = value_label(info, values.get(info.key))
        data.append({
            "setting": info.key, "label": info.title, "section": info.group,
            "value": value or "فقط در صفحهٔ خودش دیده می‌شود", "changeable_to": allowed_values(info),
        })
        cards.append(Card(CardKind.SETTING, info.title, info.group, value, target=_setting_place(scope, info)))
    return Found({"total": len(matches), "settings": data}, tuple(cards))


async def find_resellers(session: AsyncSession, scope: ToolScope, *, query: str) -> Found:
    if scope.shop_id is not None:
        raise ValueError(OWNER_ONLY)
    rows = select(BotUser, ResellerProfile.is_active).join(ResellerProfile, ResellerProfile.user_id == BotUser.id)
    if query:
        pattern = ilike_pattern(fold_search_text(query))
        rows = rows.where(or_(*(folded_column(c).like(pattern, escape="\\") for c in (BotUser.full_name, BotUser.username))))
    found = (await session.execute(rows.order_by(BotUser.id.desc()).limit(ROWS_MAX))).all()
    counts = dict((await session.execute(
        select(BotUser.reseller_id, func.count()).where(BotUser.reseller_id.in_([int(u.id) for u, _on in found]))
        .group_by(BotUser.reseller_id)
    )).all())
    data = [{
        "reseller_id": int(u.id), "name": person_name(u), "active": bool(is_on), "customers": int(counts.get(int(u.id), 0)),
    } for u, is_on in found]
    cards = tuple(Card(
        CardKind.RESELLER, row["name"], f"{to_fa_digits(row['customers'])} مشتری", "" if row["active"] else "خاموش",
        row["reseller_id"],
    ) for row in data)
    return Found({"total": await count_rows(session, rows.with_only_columns(BotUser.id)), "resellers": data}, cards)


async def top_sellers(session: AsyncSession, scope: ToolScope, *, by: str, period: str) -> Found:
    """Plans or customers with the most delivered sales of a period, by money."""
    entity = Plan if by == "plan" else BotUser
    link = Order.plan_id == Plan.id if by == "plan" else Order.user_id == BotUser.id
    clauses = [
        Order.reseller_id.is_(None) if scope.shop_id is None else Order.reseller_id == int(scope.shop_id),
        Order.status == OrderStatus.DELIVERED.value,
    ]
    in_period = period_clause(Order.created_at, period, datetime.now(timezone.utc))
    if in_period is not None:
        clauses.append(in_period)
    amount, sales = func.coalesce(func.sum(Order.amount), 0), func.count(Order.id)
    top = select(entity.id, sales.label("sales"), amount.label("amount")).join(Order, link).where(*clauses).group_by(entity.id)
    rows = (await session.execute(top.order_by(amount.desc(), entity.id).limit(ROWS_MAX))).all()
    found = {int(e.id): e for e in await session.scalars(select(entity).where(entity.id.in_([row.id for row in rows])))}
    names = {key: e.name if by == "plan" else person_name(e) for key, e in found.items()}
    data = [
        {f"{by}_id": int(r.id), "name": names[int(r.id)], "sales": int(r.sales), "amount": format_toman(int(r.amount))}
        for r in rows
    ]
    kind = CardKind.PLAN if by == "plan" else CardKind.CUSTOMER
    cards = tuple(Card(
        kind, names[int(r.id)], f"{to_fa_digits(r.sales)} فروش، {card_toman(r.amount)}", entity_id=int(r.id)
    ) for r in rows)
    return Found({"total": len(data), "top": data}, cards)


async def panel_status(_session: AsyncSession, scope: ToolScope) -> Found:
    """How many users PasarGuard has and whether its nodes are connected; no database connection is held meanwhile."""
    if scope.shop_id is not None:
        raise ValueError(OWNER_ONLY)
    pg = get_pg()
    try:
        async with py_compat.timeout(PANEL_SECONDS):
            stats, nodes = await asyncio.gather(
                pg.get_system_stats(cache_max_age=SYSTEM_SUMMARY_MAX_AGE_SEC, last_good_ok=True),
                pg.get_nodes(cache_max_age=NODE_LIST_MAX_AGE_SEC, last_good_ok=True),
            )
    except (PasarGuardError, httpx.HTTPError, TimeoutError, asyncio.TimeoutError):
        logger.warning("assistant could not read the panel status", exc_info=True)
        raise ValueError(PANEL_SILENT) from None
    users = owner_user_counts(stats)
    health = summarize_node_kinds(node_status_kind(node.get("status")) for node in nodes)
    broken = [str(n.get("name") or "")[:64] for n in nodes if node_status_kind(n.get("status")) in ("err", "warn")][:ROWS_MAX]
    data = {
        "users_total": users.total, "online": users.online, "active": users.active, "expired": users.expired,
        "volume_finished": users.limited, "disabled": users.disabled, "waiting_first_connection": users.on_hold,
        "nodes_total": health.total, "nodes_connected": health.connected, "nodes_disabled": health.disabled,
        "nodes_with_problem": broken,
    }
    card = Card(
        CardKind.PANEL, "پاسارگارد", f"{to_fa_digits(users.total)} کاربر، {to_fa_digits(users.online)} آنلاین",
        f"{to_fa_digits(health.connected)} از {to_fa_digits(health.active)} نود",
    )
    return Found(data, (card,))
