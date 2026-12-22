"""The bot's forms for PasarGuard admins, roles and users: owner, list filter and bulk change."""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.pg_actor import PgContext
from app.bot.pg_entries import PG_ADMINS_CALLBACK, PG_ROLES_CALLBACK, PG_USERS_CALLBACK, user_card
from app.bot.pg_forms import (
    CHOICE,
    MULTI,
    TOGGLE,
    Field,
    FormView,
    Option,
    PgForm,
    Saved,
    Section,
    register_form,
)
from app.bot.pg_object_forms import DAYS, GIGABYTES, KEEP_CURRENT, checked, options_of, same_options
from app.bot.nav_input import UNLIMITED_ANSWER
from app.services import pg_bulk_jobs as jobs
from app.services import pg_role_form as roles
from app.services.action_reasons import clean_reason, log_reasoned_action_as
from app.services.bot_pg_user_authz import BotPgUserGate, shop_pg_admin_usernames
from app.services.formatting import PG_USER_STATUS_FA
from app.services.pg_action_errors import NOTHING_CHANGED
from app.services.pg_admin_edit import NOT_ALLOWED as ADMIN_NOT_ALLOWED
from app.services.pg_admin_edit import NOT_FOUND as ADMIN_NOT_FOUND
from app.services.pg_admin_edit import AdminEditForm, load_editable_admin, save_admin_edit
from app.services.pg_admin_lifecycle import NewPlainAdmin, assert_may, create_plain_admin
from app.services.pg_role_admin import create_role, edit_role, load_choices, load_editable_role, load_new_role
from app.services.pg_role_ceiling import roles_within_creator
from app.services.pg_user_filters import filter_admin_names, filter_groups
from app.services.pg_user_list import STATUS_TABS, parse_pg_user_query
from app.services.pg_user_owner import NOT_ALLOWED as OWNER_NOT_ALLOWED
from app.services.pg_user_owner import change_owner, load_owner_change, may_change_owner

BULK_CALLBACK = "pgx:bulk"
FILTER_KEY = "pg_list_filter"
BULK_GROUP_PREFIX = "cg_"
NO_CHOICE = Option("", "همه")
PICK_ROLE = "نقش ادمین را انتخاب کنید"
SHOP_ADMIN = "کاربرهای این ادمین متعلق به یک نماینده است و از ربات مدیریت نمی‌شود"
PICK_ADMIN = "ادمین مالک را انتخاب کنید؛ کاربرهای نماینده‌ها از ربات تغییر نمی‌کنند"


async def admin_username(client: Any, admin_id: int) -> str:
    """The name behind the number a button carries; every rule is checked on the name afterwards."""
    listed = await client.get_admins()
    name = next((row.get("username") for row in listed if isinstance(row, Mapping) and row.get("id") == admin_id), None)
    if not name:
        raise ValueError(ADMIN_NOT_FOUND)
    return str(name)


def _role_field(offered: Collection[Mapping[str, Any]], *, empty: str) -> Field:
    choices = options_of((str(role["id"]), str(role.get("name") or role["id"])) for role in offered)
    return Field("role_id", "نقش", CHOICE, choices, empty=empty)


async def _offered_roles(client: Any) -> list[Mapping[str, Any]]:
    return [role for role in await roles_within_creator(client, await client.get_admin_roles()) if not role.get("is_owner")]


async def _load_new_admin(ctx: PgContext) -> FormView:
    actor = await ctx.page("pg_admins", owner_only=True)
    assert_may(actor.staff, "create")
    fields = (
        Field("username", "نام کاربری", empty="وارد نشده"),
        Field("password", "رمز", is_secret=True, empty="وارد نشده"),
        _role_field(await _offered_roles(actor.client), empty="انتخاب نشده"),
        Field("data_limit_gb", "سقف حجم", unit=GIGABYTES, quick=(UNLIMITED_ANSWER,)),
        Field("note", "یادداشت", can_clear=True),
    )
    values = {"username": "", "password": "", "role_id": "", "data_limit_gb": "0", "note": ""}
    return FormView("ادمین تازه", values, (Section("مشخصات", fields),), PG_ADMINS_CALLBACK, save_label="✅ ساخت ادمین",
                    note="فقط ادمین پاسارگارد ساخته می‌شود؛ نماینده و دسترسی وب از وب‌پنل اضافه می‌شود.")


async def _create_admin(ctx: PgContext, values: dict[str, str]) -> Saved:
    actor = await ctx.page("pg_admins", owner_only=True)
    if not values["role_id"]:
        raise ValueError(PICK_ROLE)
    username = await create_plain_admin(ctx.session, actor.client, actor.staff, NewPlainAdmin(
        username=values["username"], password=values["password"], role_raw=values["role_id"],
        data_limit_gb=values["data_limit_gb"], note=values["note"],
    ))
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action="pg_admin_create", target_type="pg_admin", target_id=None, reason=username
    )
    return Saved(f"ادمین «{username}» ساخته شد")


async def _load_admin(ctx: PgContext, admin_id: int) -> FormView:
    if not admin_id:
        return await _load_new_admin(ctx)
    client = (await ctx.page("pg_admins", owner_only=True)).client
    target = await load_editable_admin(ctx.session, client, await admin_username(client, admin_id))
    if not target.can_update:
        raise ValueError(ADMIN_NOT_ALLOWED)
    fields = [
        _role_field(await _offered_roles(client), empty=KEEP_CURRENT),
        Field("data_limit_gb", "سقف حجم", unit=GIGABYTES, quick=(UNLIMITED_ANSWER,)),
        Field("enabled", "فعال", TOGGLE),
        Field("note", "یادداشت", can_clear=True),
    ]
    if target.password_editable:
        fields.append(Field("password", "رمز تازه", is_secret=True, empty=KEEP_CURRENT, can_clear=True))
    values = {"role_id": str(target.role_id or ""), "data_limit_gb": target.data_limit_text,
              "enabled": checked(target.is_enabled), "note": target.note}
    return FormView(f"ویرایش ادمین {target.username}", values, (Section("مشخصات", tuple(fields)),), f"pgx:a:{admin_id}")


async def _save_admin(ctx: PgContext, admin_id: int, values: dict[str, str]) -> Saved:
    if not admin_id:
        return await _create_admin(ctx, values)
    client = (await ctx.page("pg_admins", owner_only=True)).client
    username = await admin_username(client, admin_id)
    saved = await save_admin_edit(ctx.session, client, username, AdminEditForm(
        role_raw=values["role_id"], data_limit_gb=values["data_limit_gb"], enabled=bool(values["enabled"]),
        password=values.get("password", ""), note=values["note"],
    ))
    if not saved.changed:
        return Saved(NOTHING_CHANGED)
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action="pg_admin_edit", target_type="pg_admin", target_id=saved.admin_id,
        reason=f"{username}: {'، '.join(saved.changed)}",
    )
    return Saved("ادمین ذخیره شد")


def role_form_values(role: Mapping[str, Any], choices: Mapping[str, Mapping[int, str]]) -> dict[str, str]:
    """A role under the field names the web form posts."""
    values = {"name": str(role.get("name") or "")}
    for grant in (grant for group in roles.GRANT_GROUPS for grant in group.grants):
        level = roles.grant_level(role, grant)
        values[grant.field] = str(level) if grant.is_scoped else checked(level > 0)
    limits = role.get("limits") or {}
    values |= {limit.key: limit.text(limits) for row in roles.LIMIT_ROWS for limit in row}
    for section, key, _label, _help, default in (*roles.SWITCHES, *roles.STATUS_SWITCHES):
        values[key] = checked(roles.switch_value(role, section, key, default))
    for noun, key, _title in roles.ALLOWED_LISTS:
        allowed = roles.allowed_ids(role, key)
        values[f"{noun}_choice"] = "all" if allowed is None else "only"
        values |= {f"{noun}_{item}": checked(item in (allowed or [])) for item in choices[noun]}
    return values


def _grant_field(grant: roles.Grant) -> Field:
    if not grant.is_scoped:
        return Field(grant.field, grant.label, TOGGLE)
    return Field(grant.field, grant.label, CHOICE, options_of((str(value), text) for value, text in roles.SCOPE_LABELS))


def _allowed_fields(choices: Mapping[str, Mapping[int, str]]) -> list[Field]:
    fields = []
    for noun, _key, title in roles.ALLOWED_LISTS:
        choice = f"{noun}_choice"
        fields += [
            Field(choice, title, CHOICE, options_of((("all", "همه"), ("only", "فقط انتخاب‌شده‌ها")))),
            Field(f"{noun}_list", f"انتخاب {title}", MULTI, empty="هیچ‌کدام", when=(choice, ("only",)),
                  options=options_of((f"{noun}_{item}", name) for item, name in choices[noun].items())),
        ]
    return fields


def _switch_fields(rows: tuple[tuple[Any, ...], ...]) -> tuple[Field, ...]:
    return tuple(Field(key, label, TOGGLE, hint=hint) for _section, key, label, hint, _default in rows)


def _role_sections(choices: Mapping[str, Mapping[int, str]]) -> tuple[Section, ...]:
    grants = (
        Section(f"{'⚠️' if group.is_risky else '🔓'} {group.title}", tuple(map(_grant_field, group.grants)))
        for group in roles.GRANT_GROUPS
    )
    limits = tuple(
        Field(limit.key, limit.label, unit=limit.unit, empty="بدون سقف", can_clear=True)
        for row in roles.LIMIT_ROWS for limit in row
    )
    return (
        Section("🏷 نام", (Field("name", "نام"),)), *grants, Section("📏 سقف‌ها", limits),
        Section("📁 گروه، قالب و امکانات", (*_allowed_fields(choices), *_switch_fields(roles.SWITCHES))),
        Section("⛔ پر شدن حجم یا غیرفعال شدن", _switch_fields(roles.STATUS_SWITCHES)),
    )


async def _load_role(ctx: PgContext, role_id: int) -> FormView:
    client = (await ctx.panel_owner()).client
    role = await load_editable_role(client, role_id) if role_id else await load_new_role(client)
    choices = await load_choices(client)
    values, sections = role_form_values(role, choices), _role_sections(choices)
    if not role_id:
        return FormView("نقش تازه", values, sections, PG_ROLES_CALLBACK, save_label="✅ ساخت نقش")
    return FormView(
        "ویرایش نقش", {**values, "stamp": roles.role_stamp(role)}, sections, f"pgx:r:{role_id}",
        note="تغییر نقش بلافاصله برای همهٔ ادمین‌هایی که این نقش را دارند اعمال می‌شود.",
    )


async def _save_role(ctx: PgContext, role_id: int, values: dict[str, str]) -> Saved:
    client = (await ctx.panel_owner()).client
    name = values["name"].strip()
    if role_id:
        change = await edit_role(client, role_id, values)
        if not change:
            return Saved(NOTHING_CHANGED)
        action, reason, text = "pg_role_edit", roles.changes_text(name, change), "نقش ذخیره شد"
    else:
        role_id = int((await create_role(client, values)).get("id") or 0)
        action, reason, text = "pg_role_create", name, "نقش ساخته شد"
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action=action, target_type="pg_role", target_id=role_id or None, reason=reason
    )
    return Saved(text)


async def _owner_gate(ctx: PgContext, user_id: int) -> BotPgUserGate:
    gate = await ctx.user_gate("read", user_id)
    if not may_change_owner(gate.staff):
        raise ValueError(OWNER_NOT_ALLOWED)
    return gate


async def _load_owner(ctx: PgContext, user_id: int) -> FormView:
    gate = await _owner_gate(ctx, user_id)
    change = await load_owner_change(ctx.session, gate.pg_client, gate.pg_user)
    fields = (
        Field("admin_username", "مالک تازه", CHOICE, (Option("", "انتخاب نشده"), *same_options(change.candidates))),
        Field("reason", "علت", empty="وارد نشده"),
    )
    return FormView(
        f"تغییر مالک {change.username}", {"admin_username": "", "reason": ""}, (Section("مالک", fields),),
        user_card(user_id), save_label="✅ تغییر مالک", note=f"مالک فعلی: {change.owner or '—'}",
    )


async def _save_owner(ctx: PgContext, user_id: int, values: dict[str, str]) -> Saved:
    reason = clean_reason(values["reason"])
    gate = await _owner_gate(ctx, user_id)
    owner = await change_owner(ctx.session, gate.pg_client, gate.pg_user, values["admin_username"])
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action="pg_owner_change", target_type="pg_user", target_id=user_id, reason=reason
    )
    return Saved(f"مالک کاربر به «{owner}» تغییر کرد")


def _without_shops(admins: Collection[str], shops: Collection[str]) -> list[str]:
    return [name for name in admins if name.strip().lower() not in shops]


def _status_field() -> Field:
    return Field("status", "وضعیت", CHOICE, (NO_CHOICE, *options_of((key, PG_USER_STATUS_FA[key]) for key in STATUS_TABS)))


async def _load_filter(ctx: PgContext, _object_id: int) -> FormView:
    gate = await ctx.user_gate("list")
    groups, admins = await asyncio.gather(
        filter_groups(gate.pg_client, gate.staff), filter_admin_names(gate.pg_client, gate.staff)
    )
    fields = [_status_field(), Field("group", "عضو گروه", CHOICE, (
        NO_CHOICE, *options_of((str(group["id"]), str(group.get("name") or group["id"])) for group in groups)
    ))]
    if admins is not None:
        fields.append(Field("admin", "ادمین مالک", CHOICE, (NO_CHOICE, *same_options(_without_shops(admins, gate.shop_pg_admins)))))
    chosen = (await ctx.state.get_data()).get(FILTER_KEY) or {}
    values = {name: str(chosen.get(name) or "") for name in ("status", "group", "admin")}
    return FormView("فیلتر کاربران", values, (Section("فیلتر", tuple(fields)),), PG_USERS_CALLBACK, save_label="✅ اعمال فیلتر")


async def _save_filter(ctx: PgContext, _object_id: int, values: dict[str, str]) -> Saved:
    gate = await ctx.user_gate("list")
    if values.get("admin", "").strip().lower() in gate.shop_pg_admins:
        raise ValueError(SHOP_ADMIN)
    query = parse_pg_user_query(values, gate.staff or {})
    chosen = {name: value for name, value in (("status", query.status), ("group", query.group), ("admin", query.admin)) if value}
    await ctx.state.update_data({FILTER_KEY: chosen})
    return Saved("فیلتر اعمال شد" if chosen else "فیلتری انتخاب نشده است", f"{PG_USERS_CALLBACK}:p:0", "👥 دیدن فهرست")


class BulkForm(dict[str, str]):
    """The draft's values with the one repeated field a web form can post."""

    def getlist(self, name: str) -> list[str]:
        if name != "change_groups":
            return [self[name]] if name in self else []
        return [value for key, value in self.items() if key.startswith(BULK_GROUP_PREFIX) and value]


async def assert_outside_shops(session: AsyncSession, admin: str | None) -> None:
    """A bulk change of the bot never reaches a shop's users, as its user list does not show them."""
    shops = await shop_pg_admin_usernames(session)
    if admin and admin.strip().lower() in shops:
        raise ValueError(SHOP_ADMIN)
    if shops and not admin:
        raise ValueError(PICK_ADMIN)


def _bulk_change_fields(groups: Mapping[int, str]) -> tuple[Field, ...]:
    return (
        Field("what", "چه چیزی", CHOICE, options_of((("time", "زمان"), ("volume", "حجم"), ("groups", "گروه")))),
        Field("direction", "جهت", CHOICE, options_of((("add", "افزودن"), ("remove", "کم کردن")))),
        Field("days", "تعداد روز", unit=DAYS, when=("what", ("time",))),
        Field("gigabytes", "حجم", unit=GIGABYTES, when=("what", ("volume",))),
        Field("change_groups", "گروه‌ها", MULTI, when=("what", ("groups",)), options=tuple(
            Option(f"{BULK_GROUP_PREFIX}{group_id}", name, on=str(group_id)) for group_id, name in groups.items()
        )),
    )


async def _load_bulk(ctx: PgContext, _object_id: int) -> FormView:
    client = (await ctx.panel_owner()).client
    await jobs.assert_panel_owner(client)
    choices, shops = await jobs.load_choices(client), await shop_pg_admin_usernames(ctx.session)
    anyone = Option("", "انتخاب نشده") if shops else NO_CHOICE
    covered = (
        _status_field(),
        Field("group", "عضو گروه", CHOICE, (NO_CHOICE, *options_of((str(key), name) for key, name in choices.groups.items()))),
        Field("admin", "ادمین مالک", CHOICE, (anyone, *same_options(_without_shops(choices.admins, shops)))),
    )
    return FormView(
        "عملیات گروهی", {"what": "time", "direction": "add", "status": "", "group": "", "admin": ""},
        (Section("✏️ تغییر", _bulk_change_fields(choices.groups)), Section("👥 کدام کاربران", covered)), BULK_CALLBACK,
        save_label="🔎 بررسی تعداد کاربران", note="اول تعداد کاربرها را می‌بینید و بعد اجرا می‌کنید.",
    )


async def _save_bulk(ctx: PgContext, _object_id: int, values: dict[str, str]) -> Saved:
    client = (await ctx.panel_owner()).client
    await assert_outside_shops(ctx.session, values["admin"])
    draft = await jobs.save_draft(ctx.session, client, BulkForm(values), actor=ctx.log_actor.label)
    return Saved(f"{draft.total} کاربر با این شرط‌ها پیدا شد؛ هنوز چیزی تغییر نکرده است", BULK_CALLBACK, "🔎 بررسی و اجرا")


ADMIN_FORM = register_form(PgForm("adm", _load_admin, _save_admin))
ROLE_FORM = register_form(PgForm("role", _load_role, _save_role))
OWNER_FORM = register_form(PgForm("own", _load_owner, _save_owner))
FILTER_FORM = register_form(PgForm("filt", _load_filter, _save_filter))
BULK_FORM = register_form(PgForm("bulk", _load_bulk, _save_bulk))
