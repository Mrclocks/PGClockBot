"""«امکانات بیشتر» of a PasarGuard user in the bot: devices, traffic, note and owner.

Each button shows only while the person's own role allows it, and every tap checks the role and the user again.
"""

from __future__ import annotations

import html
from typing import Any

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.pg_actor import PgContext, PgContextMiddleware
from app.bot.pg_forms import open_callback
from app.bot.pg_people_forms import NOTE_FORM, OWNER_FORM, user_extras
from app.bot.pg_screens import ROOT, Screen, act_with_reason, button, line, show, titled
from app.bot.pg_usage_text import usage_lines
from app.services import bot_feedback_texts as feedback
from app.services.action_reasons import log_reasoned_action_as
from app.services.bot_pg_user_authz import BotPgUserGate
from app.services.numbers import to_fa_digits
from app.services.pg_access import staff_pg_action, staff_user_actions
from app.services.pg_quota import assert_can_mutate_owned_users
from app.services.pg_usage_chart import usage_query
from app.services.pg_user_devices import load_user_devices, remove_device
from app.services.pg_user_owner import may_change_owner
from app.services.web_numbers import display_datetime

router = Router(name="pg_user_extras_bot")
router.callback_query.middleware(PgContextMiddleware())

SHOWN_DEVICES = 20
REMOVE_LABEL = "علت حذف دستگاه"


def devices_callback(user_id: int, *_rest: int) -> str:
    return f"{ROOT}:d:{user_id}"


def _name(gate: BotPgUserGate, user_id: int) -> str:
    return str((gate.pg_user or {}).get("username") or user_id)


async def extras_screen(ctx: PgContext, user_id: int) -> Screen:
    gate = await ctx.user_gate("read", user_id)
    staff = gate.staff or {}
    entries = [
        (staff_pg_action(staff, "hwids", "read"), "📱 دستگاه‌ها", devices_callback(user_id)),
        (True, "📊 مصرف روزانه", f"{ROOT}:uu:{user_id}"),
        (staff_user_actions(staff)["update"], "📝 یادداشت", open_callback(NOTE_FORM.key, user_id)),
        (may_change_owner(staff), "🔀 تغییر مالک", open_callback(OWNER_FORM.key, user_id)),
    ]
    rows = [[button(label, data)] for allowed, label, data in entries if allowed]
    note = str((gate.pg_user or {}).get("note") or "").strip()
    return Screen(titled(f"⚙️ {_name(gate, user_id)}", [line("یادداشت", note or "—")]), rows, f"adm:pg:u:{user_id}")


async def usage_screen(ctx: PgContext, user_id: int) -> Screen:
    gate = await ctx.user_gate("read", user_id)
    answer = await gate.pg_client.get_user_usage(user_id, **usage_query())
    return Screen(titled(f"📊 مصرف {_name(gate, user_id)}", usage_lines(answer)), [], user_extras(user_id))


async def _device_gate(ctx: PgContext, user_id: int, action: str) -> BotPgUserGate:
    gate = await ctx.user_gate("read", user_id)
    if not staff_pg_action(gate.staff or {}, "hwids", action):
        raise ValueError(feedback.ACTION_NOT_ALLOWED)
    if action == "delete":
        await assert_can_mutate_owned_users(gate.staff or {}, session=ctx.session, client=gate.pg_client)
    return gate


async def devices_screen(ctx: PgContext, user_id: int) -> Screen:
    gate = await _device_gate(ctx, user_id, "read")
    listing = await load_user_devices(gate.pg_client, gate.pg_user or {})
    can_remove = staff_pg_action(gate.staff or {}, "hwids", "delete")
    lines = [line("سقف دستگاه", listing.limit_label), line("ثبت‌شده", to_fa_digits(f"{listing.count} دستگاه")), ""]
    rows: list[list[Any]] = []
    for number, device in enumerate(listing.devices[:SHOWN_DEVICES], start=1):
        system = f" · {html.escape(device.system)}" if device.system else ""
        lines.append(
            f"{to_fa_digits(number)}. <b>{html.escape(device.name)}</b>{system}\n"
            f"<code>{html.escape(device.short_hwid)}</code> · آخرین استفاده {display_datetime(device.last_used_at)}"
        )
        if can_remove and device.id:
            label = to_fa_digits(f"{number}. ") + device.name
            rows.append([button(f"🗑 {label}", f"{ROOT}:dd:{user_id}:{device.id}")])
    if not listing.devices:
        lines.append("هنوز دستگاهی ثبت نشده است.")
    elif listing.count > SHOWN_DEVICES:
        lines.append(to_fa_digits(f"فقط {SHOWN_DEVICES} دستگاه تازه‌تر نشان داده شده است."))
    if rows:
        rows.append([button("🧹 حذف همهٔ دستگاه‌ها", f"{ROOT}:dr:{user_id}")])
    return Screen(titled(f"📱 دستگاه‌های {listing.username}", lines), rows, user_extras(user_id))


async def _may_remove(ctx: PgContext, user_id: int, *_device: int) -> None:
    await _device_gate(ctx, user_id, "delete")


async def _log(ctx: PgContext, action: str, user_id: int, reason: str) -> None:
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action=action, target_type="pg_user", target_id=user_id, reason=reason
    )


async def _remove_one(ctx: PgContext, user_id: int, device_id: int, reason: str) -> str:
    gate = await _device_gate(ctx, user_id, "delete")
    device = await remove_device(gate.pg_client, user_id, device_id)
    await _log(ctx, "pg_device_delete", user_id, reason)
    return f"دستگاه «{device.name}» حذف شد"


async def _remove_all(ctx: PgContext, user_id: int, reason: str) -> str:
    gate = await _device_gate(ctx, user_id, "delete")
    await gate.pg_client.reset_user_hwids(user_id)
    await _log(ctx, "pg_devices_reset", user_id, reason)
    return "همهٔ دستگاه‌های کاربر حذف شد؛ هر دستگاه با اتصال بعدی دوباره ثبت می‌شود"


@router.callback_query(F.data.startswith(f"{ROOT}:u:"))
async def user_extras_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, extras_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:uu:"))
async def user_usage_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, usage_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:d:"))
async def user_devices_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, devices_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:dd:"))
async def user_device_remove(callback: CallbackQuery, ctx: PgContext) -> None:
    await act_with_reason(
        callback, ctx, 2, label=REMOVE_LABEL, back=devices_callback, check=_may_remove, act=_remove_one
    )


@router.callback_query(F.data.startswith(f"{ROOT}:dr:"))
async def user_devices_remove_all(callback: CallbackQuery, ctx: PgContext) -> None:
    await act_with_reason(
        callback, ctx, 1, label="علت حذف همهٔ دستگاه‌ها", back=devices_callback, check=_may_remove, act=_remove_all
    )
