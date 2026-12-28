"""The bot's one form for creating and editing a PasarGuard user; the fields and rules of the web panel's forms."""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping
from http import HTTPStatus
from typing import Any

from app.bot.nav_input import UNLIMITED_ANSWER, zero_answer
from app.bot.pg_actor import PgContext
from app.bot.pg_entries import PG_HUB_CALLBACK, PG_USERS_CALLBACK, user_card
from app.bot.pg_forms import CHOICE, MULTI, Field, FormView, Option, PgForm, Saved, Section, register_form
from app.bot.pg_object_forms import DAYS, GIGABYTES, options_of
from app.services.device_limit import device_limit_form_value
from app.services.pasarguard import PasarGuardError, as_list, user_group_ids
from app.services.pg_access import staff_user_actions
from app.services.pg_action_errors import NOTHING_CHANGED
from app.services.pg_user_edit import days_prefill, volume_prefill
from app.services.pg_user_write import (
    CUSTOM_MODE,
    TEMPLATE_MODE,
    edit_pg_user,
    must_use_template,
    offered_groups,
)
from app.services.plans_catalog import filter_templates_for_staff
from app.services.service_import_assign import may_assign_existing_services
from app.services.subscription_creation import create_subscription

GROUP_PREFIX = "group_"
NO_WAY_TO_CREATE = "نقش شما فقط ساخت از قالب را مجاز می‌داند و قالبی در دسترس شما نیست"
_CUSTOM_ONLY = ("mode", (CUSTOM_MODE,))
_TEMPLATE_ONLY = ("mode", (TEMPLATE_MODE,))


def _group_field(groups: list[dict[str, Any]], when: tuple[str, tuple[str, ...]] | None = None) -> list[Field]:
    """The group picker, left out for an account that is offered no group."""
    options = tuple(
        Option(f"{GROUP_PREFIX}{group['id']}", str(group.get("name") or group["id"]), on=str(group["id"]))
        for group in groups if group.get("id")
    )
    return [Field("groups", "گروه‌ها", MULTI, options, empty="انتخاب نشده", when=when)] if options else []


def _limit_fields(when: tuple[str, tuple[str, ...]] | None = None, *, no_days: str = "بدون انقضا") -> list[Field]:
    return [
        Field("data_limit_gb", "حجم", unit=GIGABYTES, empty="نامحدود", quick=(UNLIMITED_ANSWER,), when=when),
        Field("duration_days", "مدت", unit=DAYS, empty=no_days, quick=(zero_answer("بدون انقضا"),), when=when,
              hint="از همین حالا حساب می‌شود"),
        Field("hwid_limit", "سقف دستگاه", empty="پیش‌فرض پنل", quick=(UNLIMITED_ANSWER,), can_clear=True, when=when),
    ]


_CUSTOMER = Field(
    "customer", "مشتری", empty="بدون مشتری", can_clear=True,
    hint="اختیاری؛ آیدی عددی یا یوزرنیم تلگرام کسی که ربات را باز کرده است. ربات به او خبر می‌دهد",
)
_NOTE = Field("note", "یادداشت", can_clear=True, hint="فقط در پنل و ربات مدیریت دیده می‌شود")


async def _templates(client: Any, staff: dict) -> list[dict[str, Any]]:
    """The templates to offer; none for a role that may not list them."""
    try:
        listed = as_list(await client.get_user_templates_simple(), "templates")
    except PasarGuardError as exc:
        if exc.status_code != HTTPStatus.FORBIDDEN:
            raise
        return []
    return filter_templates_for_staff([row for row in listed if row.get("id")], staff)


def _mode_field(modes: Collection[str]) -> list[Field]:
    labels = ((TEMPLATE_MODE, "از قالب"), (CUSTOM_MODE, "سفارشی"))
    return [Field("mode", "نوع ساخت", CHOICE, options_of(labels))] if len(modes) > 1 else []


async def _load_new(ctx: PgContext) -> FormView:
    gate = await ctx.user_gate("create")
    staff = gate.staff or {}
    templates, groups = await asyncio.gather(_templates(gate.pg_client, staff), offered_groups(gate.pg_client, staff))
    modes = [TEMPLATE_MODE] if templates else []
    modes += [] if must_use_template(staff) else [CUSTOM_MODE]
    if not modes:
        raise ValueError(NO_WAY_TO_CREATE)
    choices = options_of((str(row["id"]), str(row.get("name") or row["id"])) for row in templates)
    fields = (
        Field("username", "نام کاربری", hint="۳ تا ۳۲ حرف انگلیسی، عدد یا _"),
        *_mode_field(modes),
        Field("template_id", "قالب", CHOICE, choices, empty="انتخاب نشده", when=_TEMPLATE_ONLY),
        *_group_field(groups, _CUSTOM_ONLY), *_limit_fields(_CUSTOM_ONLY),
        *([_CUSTOMER] if may_assign_existing_services(staff) else []), _NOTE,
    )
    values = {"mode": modes[0], "template_id": choices[0].value if len(choices) == 1 else ""}
    back = PG_USERS_CALLBACK if staff_user_actions(staff)["read"] else PG_HUB_CALLBACK
    return FormView("کاربر تازه", values, (Section("مشخصات", fields),), back, save_label="✅ ساخت کاربر")


def _edit_values(user: Mapping[str, Any], offered: Collection[int]) -> dict[str, str]:
    """The user under the web form's names; ``*_was`` is what an untouched rounded value is compared with."""
    volume, days = volume_prefill(user), days_prefill(user)
    return {
        "data_limit_gb": volume, "data_limit_gb_was": volume, "duration_days": days, "duration_days_was": days,
        "hwid_limit": device_limit_form_value(user.get("hwid_limit")), "note": str(user.get("note") or ""),
        **{f"{GROUP_PREFIX}{group}": str(group) for group in user_group_ids(dict(user)) if group in offered},
    }


async def _load_edit(ctx: PgContext, user_id: int) -> FormView:
    gate = await ctx.user_gate("update", user_id)
    user = gate.pg_user or {}
    groups = await offered_groups(gate.pg_client, gate.staff or {})
    no_days = "منقضی شده" if str(user.get("status") or "") == "expired" else "بدون انقضا"
    fields = (*_group_field(groups), *_limit_fields(no_days=no_days), _NOTE)
    values = _edit_values(user, {int(group["id"]) for group in groups if group.get("id")})
    return FormView(
        f"ویرایش {user.get('username') or user_id}", values, (Section("مشخصات", fields),), user_card(user_id)
    )


async def _load_user(ctx: PgContext, user_id: int) -> FormView:
    return await (_load_edit(ctx, user_id) if user_id else _load_new(ctx))


async def _save_user(ctx: PgContext, user_id: int, values: dict[str, str]) -> Saved:
    groups = [int(value) for name, value in values.items() if name.startswith(GROUP_PREFIX) and value]
    if user_id:
        gate = await ctx.user_gate("update", user_id)
        saved = await edit_pg_user(
            ctx.session, gate.pg_client, gate.staff or {}, gate.pg_user or {}, values, group_ids=groups
        )
        return Saved(f"کاربر {saved.username} ذخیره شد{saved.charged}" if saved.is_changed else NOTHING_CHANGED)
    gate = await ctx.user_gate("create")
    staff = gate.staff or {}
    created = await create_subscription(
        ctx.session, gate.pg_client, staff, values, group_ids=groups,
        default_note=f"telegram admin · {ctx.db_user.telegram_id}",
    )
    text = f"{created.message}\n\n⚠️ {created.warning}" if created.warning else created.message
    if created.saved.user_id and staff_user_actions(staff)["read"]:
        return Saved(text, user_card(created.saved.user_id), "👤 کارت کاربر")
    return Saved(text)


USER_FORM = register_form(PgForm("user", _load_user, _save_user))
