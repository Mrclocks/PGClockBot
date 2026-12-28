"""Shop bot: the packages a representative offers its sub-representatives. List, card, forms, on/off, delete.

The acting representative comes from the bot the update arrived on; ``child_packages`` checks the package
of a callback against its own on every tap and again when a form is saved.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.form_wizard import (
    BotContext,
    Choice,
    Step,
    Wizard,
    register_wizard,
    start_callback,
    start_wizard,
    whole_number,
)
from app.bot.handlers.reseller_reps import NO_GROUP_CHOICE, child_manager, package_line
from app.bot.list_pages import PAGE_SUFFIX, Page, page_line, page_number, page_of, pager_row
from app.bot.nav_inline import present_nav_panel
from app.bot.nav_input import CLEAR_ANSWER, UNLIMITED_ANSWER, zero_answer
from app.bot.plan_catalog_entries import OPEN_CATEGORIES_PREFIX
from app.bot.plans_audience_tabs import shop_plans_keyboard
from app.bot.sub_representative_entries import PACKAGES_CALLBACK, PANEL_CALLBACK, SALES_CALLBACK
from app.db.models import ChildPackage
from app.services import child_packages as packages
from app.services.authz import authz_from_staff, can_shop
from app.services.catalog_pricing import MAX_PRICE
from app.services.child_sales import sales_state
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_number, format_toman
from app.services.plan_categories import AUDIENCE_CHILDREN, list_categories
from app.services.representative_child_period import MAX_DAYS
from app.services.representative_share_changes import MAX_GB, MAX_USERS
from app.services.representative_shares import ShareError
from app.services.user_errors import domain_error_text

logger = logging.getLogger(__name__)
# The first field of the sales settings (``SALES_FIELDS``), set to «on».
TURN_ON = f"{SALES_CALLBACK}:0:1"
router = Router(name="child_packages_bot")

PAGE_SIZE = 10
NO_ACCESS = "پلن زیرمجموعه برای این حساب فعال نیست"
FAILED = "انجام نشد؛ چند لحظه بعد دوباره تلاش کنید"
EMPTY = "هنوز پلنی نساخته‌اید."
INTRO = "هر پلن حجم، زمان، گروه‌ها و دسترسی‌های یک زیرمجموعه را یک‌جا نگه می‌دارد."
SAVED = "پلن «{name}» ذخیره شد."
OFF_NOTE = "✅ خاموش شد. زیرمجموعه‌هایی که این پلن را دارند تمدیدش می‌کنند."
ON_NOTE = "✅ روشن شد."
ASK_DELETE = "پلن «{name}» حذف شود؟"
UNKNOWN_FIELD = "این بخش عوض نشد؛ پلن را دوباره باز کنید"

FIELD = "field"
ALL_FIELDS = "_all"
# The value typed for no description at all.
NO_TEXT = CLEAR_ANSWER.value


def _asked(name: str) -> Callable[[dict[str, Any]], bool]:
    """Whether the form asks this field: a new package asks the main ones, an edit only the chosen one."""
    return lambda values: name in values.get(ALL_FIELDS, ()) or values.get(FIELD) == name


def _text(raw: str) -> str:
    text = raw.strip()
    if len(text) > packages.TEXT_MAX:
        raise ValueError(packages.TEXT_TOO_LONG)
    return "" if text == NO_TEXT else text


def _name(raw: str) -> str:
    name = " ".join(raw.split())
    if not 0 < len(name) <= packages.NAME_MAX:
        raise ValueError(packages.NAME_NEEDED)
    return name


async def _package(session: AsyncSession, staff: Any, values: dict[str, Any]) -> ChildPackage | None:
    package_id = values.get("package_id")
    return await packages.own_package(session, staff, int(package_id)) if package_id else None


async def _categories(session: AsyncSession, staff: Any, _values: dict[str, Any]) -> list[Choice]:
    listed = await list_categories(session, staff, active_only=True, audience=AUDIENCE_CHILDREN)
    return [*(Choice(str(category.id), category.name) for category in listed), Choice("", "بدون دسته")]


async def _choices(session: AsyncSession, staff: Any, values: dict[str, Any]) -> packages.PackageChoices | None:
    """What can be switched; None when the groups cannot be read, and the question is left out."""
    try:
        return await packages.choices_for(session, staff, await _package(session, staff, values))
    except (ShareError, PermissionError):
        logger.info("choices for a sub-representative package are unknown", exc_info=True)
        return None


async def _groups(session: AsyncSession, staff: Any, values: dict[str, Any]) -> list[Choice]:
    choices = await _choices(session, staff, values)
    return [Choice(str(c.id), c.name, c.chosen) for c in choices.groups.choices] if choices else []


async def _permissions(session: AsyncSession, staff: Any, values: dict[str, Any]) -> list[Choice]:
    choices = await _choices(session, staff, values)
    return [Choice(p.key, p.label, p.key in choices.permissions.chosen) for p in choices.permissions.choices] if choices else []


FIELD_STEPS = (
    Step("name", "نام پلن", "نام پلن را بفرستید؛ مثلاً «نقره‌ای».", parse=_name),
    Step("category_id", "دسته", "این پلن زیر کدام دسته بیاید؟", load_choices=_categories),
    Step("gb", "حجم (گیگ)", "این پلن چند گیگ حجم می‌دهد؟ موقع دادن پلن، از پلن خود شما کم می‌شود.",
         parse=whole_number("حجم", 1, MAX_GB)),
    Step("users", "سقف کاربر", "حداکثر چند کاربر بسازد؟", parse=whole_number("سقف کاربر", 0, MAX_USERS), quick=(UNLIMITED_ANSWER,)),
    Step("duration_days", "مدت (روز)", "هر دوره چند روز است؟", parse=whole_number("مدت", 0, MAX_DAYS),
         quick=(zero_answer("♾ تا پایان اشتراک من"),)),
    Step("price", "قیمت (تومان)", "قیمت هر دوره چند تومان است؟", parse=whole_number("قیمت", 0, MAX_PRICE),
         quick=(zero_answer("🎁 رایگان"),)),
    Step("groups", "گروه‌ها", "در کدام گروه‌ها سرویس بسازد؟ روشن‌ها را انتخاب و «ادامه» را بزنید.", load_choices=_groups, multi=True),
    Step("permissions", "دسترسی‌ها", "به کدام بخش‌ها دسترسی داشته باشد؟ روشن‌ها را انتخاب و «ادامه» را بزنید.",
         load_choices=_permissions, multi=True),
    Step("description", "توضیح", "توضیح کوتاه پلن را بفرستید؛ زیر نام پلن در ربات دیده می‌شود.", parse=_text, quick=(CLEAR_ANSWER,)),
)
STEPS = tuple(replace(step, when=_asked(step.field)) for step in FIELD_STEPS)
NEW_FIELDS = ("name", "gb", "users", "duration_days", "price", "groups")
FIELD_CHOICES = tuple(Choice(step.field, step.label.split(" (")[0]) for step in FIELD_STEPS)
LABELS: dict[str, Callable[[Any], str]] = {
    "gb": format_number, "users": lambda value: format_number(value) if value else "نامحدود",
    "duration_days": lambda value: format_number(value) if value else "تا پایان اشتراک شما",
    "price": lambda value: format_number(value) if value else "رایگان", "description": lambda value: value or "بدون توضیح",
}
# Fields of the form that are not saved under their own name, or need another type.
SAVED_AS: dict[str, Callable[[Any], dict[str, Any]]] = {
    "groups": lambda value: {"group_ids": tuple(int(group_id) for group_id in value)},
    "permissions": lambda value: {"permissions": tuple(value)},
}


async def _new_fields(session: AsyncSession, staff: Any, _values: dict[str, Any]) -> dict[str, Any]:
    has_categories = bool(await list_categories(session, staff, active_only=True, audience=AUDIENCE_CHILDREN))
    return {ALL_FIELDS: [*NEW_FIELDS, *(["category_id"] if has_categories else [])]}


async def _save(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    package = await _package(session, staff, values)
    base = packages.values_of(package) if package is not None else packages.PackageValues(name="", gb=0)
    changes: dict[str, Any] = {}
    for step in FIELD_STEPS:
        if step.field in values:
            changes |= SAVED_AS.get(step.field, lambda value, key=step.field: {key: value})(values[step.field])
    if package is not None and not changes:
        # The switches were left out: the panel did not answer, or there is nothing to choose from.
        raise ValueError(NO_GROUP_CHOICE if values.get(FIELD) == "groups" else UNKNOWN_FIELD)
    saved = await packages.save_package(session, staff, replace(base, **changes), package_id=package.id if package else None)
    return html.escape(SAVED.format(name=saved.name))


NEW_WIZARD = register_wizard(Wizard(
    key="kidpk", title="پلن تازهٔ زیرمجموعه", intro="دسترسی‌ها مثل معمول داده می‌شود؛ بعد از ساخت از کارت پلن عوضش کنید.",
    steps=STEPS, authorize=child_manager, submit=_save, back=lambda _staff: PACKAGES_CALLBACK, labels=LABELS,
    load_initial=_new_fields,
))
EDIT_WIZARD = register_wizard(Wizard(
    key="kidpked", title="ویرایش پلن زیرمجموعه", intro="زیرمجموعه‌هایی که این پلن را دارند، مقدار تازه را از تمدید بعد می‌گیرند.",
    steps=(Step(FIELD, "بخش", "کدام بخش را عوض می‌کنید؟", choices=FIELD_CHOICES), *STEPS),
    authorize=child_manager, submit=_save, back=lambda _staff: PACKAGES_CALLBACK, labels=LABELS,
))


def _button(text: str, action: str, package_id: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=f"{PACKAGES_CALLBACK}:{action}:{int(package_id)}")


def list_markup(page: Page[ChildPackage], *, may_sort: bool, can_turn_on: bool = False) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="✅ روشن کردن فروش در ربات", callback_data=TURN_ON)]] if can_turn_on else []
    rows += kb.pack_long_list([_button(package.name[:60], "view", package.id) for package in page.items])
    if pager := pager_row(page, PACKAGES_CALLBACK):
        rows.append(pager)
    rows.append([InlineKeyboardButton(text="➕ پلن تازه", callback_data=start_callback(NEW_WIZARD))])
    if may_sort:
        rows.append([InlineKeyboardButton(text="🏷 دسته‌ها", callback_data=f"{OPEN_CATEGORIES_PREFIX}{AUDIENCE_CHILDREN}")])
    rows.append([kb.back_button(None, PANEL_CALLBACK)])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    # Whoever may not open the customers' plans has no second list to switch to.
    return shop_plans_keyboard(markup, PACKAGES_CALLBACK) if may_sort else markup


def _price(package: ChildPackage) -> str:
    return format_toman(package.price) if package.price else "رایگان"


def list_text(page: Page[ChildPackage], gap: str = "") -> str:
    lines = ["📦 <b>پلن‌های زیرمجموعه</b>", INTRO, ""]
    lines += [
        f"• <b>{html.escape(p.name)}</b> — {package_line(p)} · {_price(p)}{'' if p.is_active else ' — خاموش'}" for p in page.items
    ] or [EMPTY]
    if gap:
        lines += ["", f"ℹ️ {gap}."]
    return "\n".join(lines) + page_line(page)


def card_text(package: ChildPackage, holders: int) -> str:
    lines = [
        f"📦 <b>{html.escape(package.name)}</b>", *([html.escape(package.description)] if package.description else []), "",
        f"وضعیت: <b>{'روشن' if package.is_active else 'خاموش'}</b>",
        f"قیمت: <b>{_price(package)}</b>",
        f"حجم: <b>{format_number(package.gb)} گیگ</b>",
        f"سقف کاربر: <b>{LABELS['users'](package.users)}</b>",
        f"مدت: <b>{f'{format_number(package.duration_days)} روز' if package.duration_days else 'تا پایان اشتراک شما'}</b>",
        f"زیرمجموعه‌های این پلن: <b>{format_number(holders)}</b>",
    ]
    return "\n".join(lines)


def card_markup(package: ChildPackage) -> InlineKeyboardMarkup:
    switch = _button("⏸ خاموش کردن", "off", package.id) if package.is_active else _button("✅ روشن کردن", "on", package.id)
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("✏️ ویرایش", "edit", package.id), switch], [_button("🗑 حذف", "askdel", package.id)],
        [kb.back_button(None, PACKAGES_CALLBACK)],
    ])


async def _show_list(callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], index: int, note: str = "") -> None:
    listing = await packages.package_list(session, staff)
    page = page_of(listing.packages, index, PAGE_SIZE)
    sales = await sales_state(session, staff, reads_panel=False)
    markup = list_markup(page, may_sort=can_shop(authz_from_staff(staff), "plans"), can_turn_on=sales.can_turn_on)
    await present_nav_panel(callback.message, text=(f"{note}\n\n" if note else "") + list_text(page, sales.gap), inline=markup)


async def _show_card(callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], package_id: int, note: str = "") -> None:
    package = await packages.own_package(session, staff, package_id)
    holders = (await packages.package_list(session, staff)).holders.get(package_id, 0)
    text = card_text(package, holders) + (f"\n\n{note}" if note else "")
    await present_nav_panel(callback.message, text=text, inline=card_markup(package))


async def _ask_delete(callback: CallbackQuery, session: AsyncSession, staff: dict[str, Any], package_id: int) -> None:
    package = await packages.own_package(session, staff, package_id)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [_button("🗑 حذف پلن", "delete", package_id)],
        [kb.back_button(None, f"{PACKAGES_CALLBACK}:view:{package_id}")],
    ])
    await present_nav_panel(callback.message, text=html.escape(ASK_DELETE.format(name=package.name)), inline=markup)


async def _run(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, staff: dict[str, Any], action: str, package_id: int
) -> None:
    if action == "edit":
        await packages.own_package(session, staff, package_id)
        await start_wizard(callback, state, session, wizard=EDIT_WIZARD, actor=staff, initial={"package_id": package_id})
    elif action in ("on", "off"):
        await packages.switch_package(session, staff, package_id, on=action == "on")
        await _show_card(callback, session, staff, package_id, ON_NOTE if action == "on" else OFF_NOTE)
    elif action == "askdel":
        await _ask_delete(callback, session, staff, package_id)
    elif action == "delete":
        name = await packages.delete_package(session, staff, package_id)
        await _show_list(callback, session, staff, 0, f"✅ پلن «{html.escape(name)}» حذف شد.")
    else:
        await _show_card(callback, session, staff, package_id)


@router.callback_query(F.data.regexp(rf"^{PACKAGES_CALLBACK}({PAGE_SUFFIX}\d{{1,5}}|:(view|edit|on|off|askdel|delete):\d{{1,9}})?$"))
async def child_packages_cb(
    callback: CallbackQuery, session: AsyncSession, db_user: Any, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await child_manager(session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if staff is None or callback.message is None:
        await callback.answer(NO_ACCESS, show_alert=True)
        return
    data = str(callback.data)
    try:
        if data == PACKAGES_CALLBACK or PAGE_SUFFIX in data:
            await state.clear()
            await _show_list(callback, session, staff, page_number(data))
        else:
            _prefix, action, raw_id = data.split(":")
            await _run(callback, session, state, staff, action, int(raw_id))
    except (ValueError, PermissionError) as exc:
        await rollback_quiet(session)
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    except (SQLAlchemyError, OSError):
        logger.exception("sub-representative package action failed")
        await rollback_quiet(session)
        await callback.answer(FAILED, show_alert=True)
        return
    await callback.answer()
