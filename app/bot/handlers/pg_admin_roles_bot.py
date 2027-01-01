"""PasarGuard admins and roles in the platform owner's bot: cards, traffic, reset, and a role's delete."""

from __future__ import annotations

import html
from collections.abc import Mapping
from typing import Any

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.pg_actor import PgActor, PgContext, PgContextMiddleware
from app.bot.pg_entries import PG_ADMINS_CALLBACK, PG_HUB_CALLBACK, PG_ROLES_CALLBACK
from app.bot.pg_forms import open_callback
from app.bot.pg_people_forms import ADMIN_FORM, ROLE_FORM, admin_username
from app.bot.pg_screens import ROOT, Screen, act_with_reason, button, line, show, titled
from app.bot.pg_usage_text import traffic, usage_lines
from app.services.action_reasons import REASON_MAX, log_reasoned_action_as
from app.services.formatting import pg_user_status_fa
from app.services.numbers import to_fa_digits
from app.services.pg_admin_edit import (
    NOT_ALLOWED,
    NOT_FOUND,
    AdminEditRefused,
    EditableAdmin,
    load_editable_admin,
    reset_admin_traffic,
)
from app.services.pg_access import staff_may_change_pg_admins
from app.services.pg_admin_handover import (
    Handover,
    HandoverTarget,
    delete_admin_moving_users,
    handover_reason,
    load_handover,
)
from app.services.pg_admin_lifecycle import delete_plain_admin, load_deletable_admin
from app.services.pg_admin_visibility import admins_visible_to_client
from app.services.pg_role_admin import NOT_FOUND as ROLE_NOT_FOUND
from app.services.pg_role_admin import delete_role, list_roles
from app.services.pg_user_owner import may_change_owner
from app.services.pg_usage_chart import read_admin_usage

router = Router(name="pg_admin_roles_bot")
router.callback_query.middleware(PgContextMiddleware())

ADMINS_PAGE = 30
# Telegram takes at most 100 buttons under one message.
HANDOVER_TARGETS = 90


async def _admins(ctx: PgContext) -> tuple[PgActor, list[Mapping[str, Any]]]:
    actor = await ctx.page("pg_admins", owner_only=True)
    listed = [row for row in await actor.client.get_admins() if isinstance(row, Mapping) and row.get("id")]
    return actor, await admins_visible_to_client(ctx.session, actor.client, listed)


def _admin_label(admin: Mapping[str, Any]) -> str:
    role = admin.get("role") if isinstance(admin.get("role"), Mapping) else {}
    mark = "" if admin.get("status") in (None, "", "active") else "⛔ "
    parts = [str(admin.get("username") or admin["id"]), str(role.get("name") or "")]
    return mark + " · ".join(part for part in parts if part)


async def admins_screen(ctx: PgContext, page: int) -> Screen:
    actor, admins = await _admins(ctx)
    last = max(0, len(admins) - 1) // ADMINS_PAGE
    page = min(page, last)
    shown = admins[page * ADMINS_PAGE:(page + 1) * ADMINS_PAGE]
    can_create = staff_may_change_pg_admins(actor.staff, "create")
    rows = [[button("➕ ساخت ادمین", open_callback(ADMIN_FORM.key))]] if can_create else []
    rows += [[button(_admin_label(row), admin_card(row["id"]))] for row in shown]
    pager = [
        button(label, f"{ROOT}:as:{target}")
        for label, target, exists in (("◀️ قبل", page - 1, page > 0), ("بعد ▶️", page + 1, page < last)) if exists
    ]
    count = to_fa_digits(f"{len(admins)} ادمین · صفحهٔ {page + 1} از {last + 1}")
    return Screen(titled("🛡 ادمین‌های پاسارگارد", [count]), [*rows, pager] if pager else rows, PG_HUB_CALLBACK)


async def _editable(ctx: PgContext, client: Any, username: str) -> tuple[EditableAdmin | None, str]:
    """The admin when it may be changed here, else why not."""
    try:
        return await load_editable_admin(ctx.session, client, username), ""
    except AdminEditRefused as exc:
        return None, str(exc)


async def admin_screen(ctx: PgContext, admin_id: int) -> Screen:
    actor, admins = await _admins(ctx)
    admin = next((row for row in admins if row["id"] == admin_id), None)
    if admin is None:
        raise ValueError(NOT_FOUND)
    username = str(admin.get("username") or "")
    role = admin.get("role") if isinstance(admin.get("role"), Mapping) else {}
    limit = int(admin.get("data_limit") or 0)
    lines = [
        line("نقش", role.get("name") or "—"), line("وضعیت", pg_user_status_fa(admin.get("status"))),
        line("مصرف", f"{traffic(int(admin.get('used_traffic') or 0))} از {traffic(limit) if limit else 'نامحدود'}"),
        line("یادداشت", admin.get("note") or "—"),
    ]
    target, refusal = await _editable(ctx, actor.client, username)
    entries = [
        (target is not None and target.can_update, "✏️ ویرایش", open_callback(ADMIN_FORM.key, admin_id)),
        (target is not None and target.can_reset, "🧹 ریست مصرف", f"{ROOT}:ar:{admin_id}"),
        (True, "📊 مصرف روزانه", f"{ROOT}:au:{admin_id}"),
        (target is not None and staff_may_change_pg_admins(actor.staff, "delete"), "🗑 حذف ادمین", f"{ROOT}:ad:{admin_id}"),
        (target is not None and may_change_owner(actor.staff) and staff_may_change_pg_admins(actor.staff, "delete"),
         "🔁 حذف و انتقال کاربران", f"{ROOT}:ah:{admin_id}"),
    ]
    rows = [[button(label, data)] for allowed, label, data in entries if allowed]
    return Screen(titled(f"🛡 {username}", [*lines, *(["", refusal] if refusal else [])]), rows, PG_ADMINS_CALLBACK)


def admin_card(admin_id: int) -> str:
    return f"{ROOT}:a:{admin_id}"


async def admin_usage_screen(ctx: PgContext, admin_id: int) -> Screen:
    client = (await ctx.page("pg_admins", owner_only=True)).client
    username = await admin_username(client, admin_id)
    answer = await read_admin_usage(ctx.session, client, username)
    return Screen(titled(f"📊 مصرف {username}", usage_lines(answer)), [], admin_card(admin_id))


async def _may_reset(ctx: PgContext, admin_id: int) -> None:
    client = (await ctx.page("pg_admins", owner_only=True)).client
    if not (await load_editable_admin(ctx.session, client, await admin_username(client, admin_id))).can_reset:
        raise ValueError(NOT_ALLOWED)


async def _reset(ctx: PgContext, admin_id: int, reason: str) -> str:
    client = (await ctx.page("pg_admins", owner_only=True)).client
    await reset_admin_traffic(ctx.session, client, await admin_username(client, admin_id))
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action="pg_admin_reset_usage", target_type="pg_admin", target_id=admin_id,
        reason=reason,
    )
    return "مصرف ادمین ریست شد"


async def _may_delete(ctx: PgContext, admin_id: int) -> None:
    actor = await ctx.page("pg_admins", owner_only=True)
    await load_deletable_admin(ctx.session, actor.client, actor.staff, await admin_username(actor.client, admin_id))


async def _delete_admin(ctx: PgContext, admin_id: int, reason: str) -> str:
    actor = await ctx.page("pg_admins", owner_only=True)
    username = await admin_username(actor.client, admin_id)
    name = await delete_plain_admin(ctx.session, actor.client, actor.staff, username)
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action="pg_admin_delete", target_type="pg_admin", target_id=admin_id,
        reason=f"{name}: {reason}"[:REASON_MAX],
    )
    return f"ادمین «{name}» از پاسارگارد حذف شد"


async def _handover(ctx: PgContext, admin_id: int) -> tuple[PgActor, Handover]:
    actor = await ctx.page("pg_admins", owner_only=True)
    username = await admin_username(actor.client, admin_id)
    return actor, await load_handover(ctx.session, actor.client, actor.staff, username)


async def handover_screen(ctx: PgContext, admin_id: int) -> Screen:
    _actor, handover = await _handover(ctx, admin_id)
    lines = [
        line("کاربران", to_fa_digits(handover.user_count)), line("مصرفی که منتقل می‌شود", handover.traffic_text), "",
        "ادمین مقصد را انتخاب کنید. مصرف این کاربران به مصرف او اضافه می‌شود و از سقفش کم می‌کند.",
    ]
    rows = [
        [button(f"{target.username} · {target.room_text}", f"{ROOT}:ht:{admin_id}:{target.admin_id}")]
        for target in handover.targets[:HANDOVER_TARGETS]
    ]
    return Screen(titled(f"🔁 حذف {handover.username} و انتقال کاربران", lines), rows, admin_card(admin_id))


async def _may_hand_over(ctx: PgContext, admin_id: int, target_id: int) -> tuple[Handover, HandoverTarget]:
    _actor, handover = await _handover(ctx, admin_id)
    return handover, handover.target(target_id)


def _handover_label(checked: tuple[Handover, HandoverTarget]) -> str:
    handover, target = checked
    return (
        f"ادمین «{html.escape(handover.username)}» حذف می‌شود و {to_fa_digits(handover.user_count)} کاربرش به "
        f"«{html.escape(target.username)}» می‌رسد؛ برگشت ندارد. علت"
    )


async def _hand_over(ctx: PgContext, admin_id: int, target_id: int, reason: str) -> str:
    actor = await ctx.page("pg_admins", owner_only=True)
    username = await admin_username(actor.client, admin_id)
    handover, target = await delete_admin_moving_users(ctx.session, actor.client, actor.staff, username, target_id)
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action="pg_admin_delete", target_type="pg_admin", target_id=admin_id,
        reason=handover_reason(handover, target, reason)[:REASON_MAX],
    )
    return f"ادمین «{handover.username}» حذف شد و {to_fa_digits(handover.user_count)} کاربرش به «{target.username}» رسید"


async def roles_screen(ctx: PgContext) -> Screen:
    listed = await list_roles((await ctx.panel_owner()).client)
    rows = [[button("➕ ساخت نقش", open_callback(ROLE_FORM.key))]]
    rows += [[button(role["name"], role_card(role["id"]))] for role in listed]
    return Screen(titled("🔐 نقش‌های پاسارگارد", [to_fa_digits(f"{len(listed)} نقش")]), rows, PG_HUB_CALLBACK)


def role_card(role_id: int) -> str:
    return f"{ROOT}:r:{role_id}"


async def _role(ctx: PgContext, role_id: int) -> dict[str, Any]:
    listed = await list_roles((await ctx.panel_owner()).client)
    role = next((role for role in listed if role["id"] == role_id), None)
    if role is None:
        raise ValueError(ROLE_NOT_FOUND)
    return role


async def role_screen(ctx: PgContext, role_id: int) -> Screen:
    role = await _role(ctx, role_id)
    lines = [
        line("دیدن کاربران", role["reach"]), line("تعداد کاربر", to_fa_digits(role["users"])),
        line("حجم هر کاربر", to_fa_digits(role["volume"])), line("مدت هر کاربر", to_fa_digits(role["period"])),
    ]
    rows = [] if role["is_owner"] else [[button("✏️ ویرایش", open_callback(ROLE_FORM.key, role_id))]]
    if role["can_delete"]:
        rows.append([button("🗑 حذف نقش", f"{ROOT}:rd:{role_id}")])
    if role["is_owner"]:
        lines += ["", "نقش مالک تغییر نمی‌کند."]
    return Screen(titled(f"🔐 {role['name']}", lines), rows, PG_ROLES_CALLBACK)


async def _delete_role(ctx: PgContext, role_id: int, reason: str) -> str:
    name = await delete_role(ctx.session, (await ctx.panel_owner()).client, role_id)
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action="pg_role_delete", target_type="pg_role", target_id=role_id,
        reason=f"{name}: {reason}"[:REASON_MAX],
    )
    return f"نقش «{name}» حذف شد"


async def _first_admins(ctx: PgContext) -> Screen:
    return await admins_screen(ctx, 0)


@router.callback_query(F.data == PG_ADMINS_CALLBACK)
async def admins_first(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 0, _first_admins)


@router.callback_query(F.data.startswith(f"{ROOT}:as:"))
async def admins_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, admins_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:a:"))
async def admin_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, admin_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:au:"))
async def admin_usage_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, admin_usage_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:ar:"))
async def admin_reset(callback: CallbackQuery, ctx: PgContext) -> None:
    await act_with_reason(callback, ctx, 1, label="علت ریست مصرف ادمین", back=admin_card, check=_may_reset, act=_reset)


@router.callback_query(F.data.startswith(f"{ROOT}:ad:"))
async def admin_delete(callback: CallbackQuery, ctx: PgContext) -> None:
    await act_with_reason(
        callback, ctx, 1, label="علت حذف ادمین", back=lambda _admin_id: PG_ADMINS_CALLBACK, check=_may_delete,
        act=_delete_admin,
    )


@router.callback_query(F.data == PG_ROLES_CALLBACK)
async def roles_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 0, roles_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:r:"))
async def role_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, role_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:ah:"))
async def admin_handover_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, handover_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:ht:"))
async def admin_handover(callback: CallbackQuery, ctx: PgContext) -> None:
    await act_with_reason(
        callback, ctx, 2, label=_handover_label, back=lambda _admin_id, _target_id: PG_ADMINS_CALLBACK,
        check=_may_hand_over, act=_hand_over,
    )


@router.callback_query(F.data.startswith(f"{ROOT}:rd:"))
async def role_delete(callback: CallbackQuery, ctx: PgContext) -> None:
    await act_with_reason(
        callback, ctx, 1, label="علت حذف نقش", back=lambda _role_id: PG_ROLES_CALLBACK, check=_role, act=_delete_role
    )
