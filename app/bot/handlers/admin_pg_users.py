"""Admin PasarGuard VPN users — the list, the search and a user's card with its actions.

Creating and editing a user is the form in ``app.bot.pg_user_form``.
"""

from __future__ import annotations

import html
import logging
import time
from dataclasses import dataclass
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.action_reason import ask_reason, take_reason
from app.bot.nav_inline import _hub_entry_button
from app.bot.tg_utils import answer_rich_or_text, safe_edit_text
from app.bot.pg_entries import (
    PG_CREATE_USER,
    PG_GROUPS_CALLBACK,
    PG_HUB_CALLBACK,
    PG_SEARCH_USER,
    PG_TEMPLATES_CALLBACK,
    user_card,
)
from app.bot.pg_forms import open_callback
from app.bot.pg_object_forms import GROUP_FORM, TEMPLATE_FORM
from app.bot.pg_people_forms import BULK_CALLBACK, FILTER_FORM, FILTER_KEY
from app.bot.pg_user_card import user_card_markup
from app.bot.pg_users_list_screen import PgUsersPage, parse_page_callback, pg_users_screen
from app.services.pg_user_sort import DEFAULT_SORT as DEFAULT_PG_USER_SORT, parse_pg_user_sort
from app.services.account_hold_guard import STAFF_HELD_REFUSAL, held_pg_user_ids
from app.services.service_freeze_guard import close_freezes_of_pg_user
from app.db.models import BotUser
from app.services.action_reasons import bot_actor
from app.services.chat_records import keep_sent
from app.services.customer_action_notices import NoticeTarget, log_and_notify, pg_user_targets_for_shop
from app.services.bot_pg_catalog_authz import BotPgCatalogKind, authorize_bot_pg_catalog_op, list_scoped_pg_catalog
from app.services.formatting import PG_USER_STATUS_FA, format_message, service_card
from app.services.numbers import to_fa_digits
from app.services.pg_access import staff_pg_action, staff_user_actions
from app.services.pg_user_scope import is_platform_pg_owner
from app.services.service_card_rich import build_service_card_rich
from app.services.pasarguard import (
    user_subscription_url,
)
from app.services.payg_gate import (
    reset_with_charge,
)
from app.services.redact import user_safe_error
from app.services.subscription_link_store import LinkScope, store_revoked_link
from app.services.users import current_ui_snapshot
from app.services import bot_feedback_texts as feedback

_USERS_BACK = InlineKeyboardMarkup(
    inline_keyboard=[[kb.back_button(None, "adm:pg:users")]]
)
PG_USER_CARD_TITLE = "👤 کاربر پاسارگارد"
_PG_HUB_BACK = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(None, PG_HUB_CALLBACK)]])

logger = logging.getLogger(__name__)
router = Router(name="admin_pg_users")

def _err_msg(exc: Exception) -> str:
    """Persian-friendly PasarGuard / local error for bot replies."""
    return user_safe_error(exc, fallback="خطا در ارتباط با پاسارگارد")


async def _pg_user_gate(
    db_user: BotUser,
    *,
    action: str,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
    callback=None,
    message=None,
    pg_user_id: int | None = None,
    callback_data: str | None = None,
    notify: bool = True,
):
    """Principal + AuthzContext gate (not ``_is_admin``)."""
    from app.services.bot_pg_user_authz import authorize_bot_pg_user_op

    data = callback_data
    if data is None and callback is not None:
        data = getattr(callback, "data", None)
    gate = await authorize_bot_pg_user_op(
        session,
        db_user=db_user,
        action=action,  # type: ignore[arg-type]
        callback_data=data,
        pg_user_id=pg_user_id,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
    )
    if not gate.allowed and notify:
        if callback is not None:
            await callback.answer(gate.user_message, show_alert=True)
        elif message is not None:
            await message.answer(gate.user_message)
    return gate

PAGE_SIZE = 10

class PgUserStates(StatesGroup):
    search = State()


def _user_label(u: dict) -> str:
    uname = str(u.get("username") or "—")
    status = str(u.get("status") or "")
    mark = ""
    if status in {"disabled", "limited", "expired"}:
        mark = "⛔ "
    elif status == "on_hold":
        mark = "⏸ "
    uid = u.get("id")
    return f"{mark}{uname}"[:48] if uid is not None else uname[:48]

def _filter_text(filters: dict[str, Any] | None) -> str:
    chosen = filters or {}
    parts = [PG_USER_STATUS_FA.get(str(chosen["status"]), "")] if chosen.get("status") else []
    parts += [f"گروه #{chosen['group']}"] if chosen.get("group") else []
    parts += [f"ادمین {chosen['admin']}"] if chosen.get("admin") else []
    return "، ".join(parts)


def _list_actions(staff: dict[str, Any] | None) -> list[InlineKeyboardButton]:
    """Above the users: a new one, for a role that may create, and the search."""
    ui = current_ui_snapshot()
    entries = ([PG_CREATE_USER] if staff_user_actions(staff or {})["create"] else []) + [PG_SEARCH_USER]
    return [_hub_entry_button(ui, entry) for entry in entries]


def _list_tools(staff: dict[str, Any] | None) -> list[InlineKeyboardButton]:
    tools = [InlineKeyboardButton(text="🗂 فیلتر", callback_data=open_callback(FILTER_FORM.key))]
    if is_platform_pg_owner(staff):
        tools.append(InlineKeyboardButton(text="👥 عملیات گروهی", callback_data=BULK_CALLBACK))
    return tools


async def _render_users_list(
    target: Message,
    *,
    page: int = 0,
    query: str | None = None,
    edit: bool = True,
    gate,
    sort: str = DEFAULT_PG_USER_SORT,
    filters: dict[str, Any] | None = None,
) -> None:
    from app.services.bot_pg_user_authz import list_scoped_pg_users

    query = (query or "").strip() or None
    try:
        users, total = await list_scoped_pg_users(
            gate, page=page, username=query, page_size=PAGE_SIZE, sort=sort, filters=filters
        )
    except Exception as e:
        text = format_message("❌ خطا", _err_msg(e))
        markup = _PG_HUB_BACK
        if edit:
            await safe_edit_text(target, text, reply_markup=markup)
        else:
            await target.answer(text, reply_markup=markup)
        return

    buttons = [
        InlineKeyboardButton(text=_user_label(u), callback_data=f"adm:pg:u:{int(u['id'])}")
        for u in users
        if u.get("id") is not None
    ]
    listed = PgUsersPage(
        page=page, page_size=PAGE_SIZE, count_on_page=len(users), total=total, query=query, sort=sort,
        filter_text=_filter_text(filters),
    )
    screen = pg_users_screen(
        listed, buttons, back=kb.back_button(None, PG_HUB_CALLBACK), actions=_list_actions(gate.staff),
        tools=_list_tools(gate.staff),
    )
    if edit:
        await safe_edit_text(
            target, screen.text, reply_markup=screen.markup, rich_message=screen.rich,
            text_markup=screen.text_markup,
        )
    else:
        await answer_rich_or_text(
            target, screen.text, rich_message=screen.rich, reply_markup=screen.markup,
            text_markup=screen.text_markup,
        )

async def _show_user_card(
    target: Message,
    uid: int,
    *,
    edit: bool = True,
    notice: str | None = None,
    user: dict | None = None,
    pg=None,
    staff: dict[str, Any] | None = None,
) -> None:
    if user is None:
        if pg is None:
            text = format_message("❌ خطا", feedback.ACTION_NOT_ALLOWED)
            if edit:
                await safe_edit_text(target, text, reply_markup=_USERS_BACK)
            else:
                await target.answer(text, reply_markup=_USERS_BACK)
            return
        try:
            user = await pg.get_user_by_id(uid)
        except Exception as e:
            text = format_message("❌ خطا", user_safe_error(e))
            if edit:
                await safe_edit_text(target, text, reply_markup=_USERS_BACK)
            else:
                await target.answer(text, reply_markup=_USERS_BACK)
            return
    text, rich = pg_user_card(user if isinstance(user, dict) else {}, notice=notice)
    markup = user_card_markup({**user, "id": uid}, staff)
    if edit:
        await safe_edit_text(target, text, reply_markup=markup, rich_message=rich)
    else:
        await answer_rich_or_text(target, text, rich_message=rich, reply_markup=markup)


def pg_user_card(
    user: dict, *, notice: str | None = None, ui: dict[str, str] | None = None
) -> tuple[str, InputRichMessage | None]:
    """The panel user as the text card and as the rich service card; an action result titles both.

    Row labels are the bot's service-card texts (``ui``; their defaults when not given).
    """
    text = service_card(user)
    if notice:
        text = f"{notice}\n\n{text}"
    return text, build_service_card_rich(user, ui=ui or {}, title=notice or PG_USER_CARD_TITLE)

# ----- PG hub + catalog hints (Principal-gated, not Owner middleware) -----

@router.callback_query(F.data == "adm:pg")
async def adm_pg(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    """PasarGuard hub for Owner and L1 with migrated PG pages (not platform overview)."""
    from app.bot.auth import bot_may_open_pg_hub

    if not await bot_may_open_pg_hub(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
    ):
        await callback.answer("دسترسی پاسارگارد برای این حساب تعریف نشده", show_alert=True)
        return
    await callback.answer()
    if not callback.message:
        return
    from app.bot.handlers.reply_nav import open_pg_home

    await open_pg_home(
        callback.message,
        session,
        db_user,
        state=None,
        push=False,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
    )
    return

@dataclass(frozen=True, slots=True)
class _CatalogTexts:
    kind: BotPgCatalogKind
    title: str
    empty: str
    create_label: str
    form_key: str


_GROUPS = _CatalogTexts("groups", "📁 گروه‌های پاسارگارد", "گروهی در محدوده شما یافت نشد.", "➕ ساخت گروه", GROUP_FORM.key)
_TEMPLATES = _CatalogTexts(
    "templates", "📋 تمپلیت‌های پاسارگارد", "تمپلیتی در محدوده شما یافت نشد.", "➕ ساخت تمپلیت", TEMPLATE_FORM.key
)
_CATALOG_LIMIT = 60
# Sixty names of this length stay inside one Telegram message.
_CATALOG_NAME_MAX = 40


def _catalog_rows(texts: _CatalogTexts, items: list[dict[str, Any]], staff: dict[str, Any]) -> list[list[InlineKeyboardButton]]:
    """A button per item for a role that may edit it, and the create button for one that may create."""
    rows = []
    if staff_pg_action(staff, texts.kind, "create"):
        rows.append([InlineKeyboardButton(text=texts.create_label, callback_data=open_callback(texts.form_key))])
    if staff_pg_action(staff, texts.kind, "update"):
        rows += [
            [InlineKeyboardButton(
                text=f"✏️ {item.get('name') or item['id']}"[:64], callback_data=open_callback(texts.form_key, item["id"])
            )]
            for item in items if item.get("id")
        ]
    return rows


async def _show_catalog(
    callback: CallbackQuery, session: AsyncSession | None, db_user: BotUser, texts: _CatalogTexts, **identity: Any
) -> None:
    gate = await authorize_bot_pg_catalog_op(
        session, db_user=db_user, kind=texts.kind, action="list", callback_data=callback.data, **identity
    )
    if not gate.allowed:
        await callback.answer(gate.user_message, show_alert=True)
        return
    await callback.answer()
    lines, items = [f"<b>{texts.title}</b>", ""], []
    try:
        listed = await list_scoped_pg_catalog(gate, kind=texts.kind)
        items = [item for item in listed if isinstance(item, dict)][:_CATALOG_LIMIT]
        lines += [f"#{item.get('id')} <b>{html.escape(str(item.get('name') or item.get('id'))[:_CATALOG_NAME_MAX])}</b>"
                  for item in items]
        lines += [] if items else [texts.empty]
        if len(listed) > _CATALOG_LIMIT:
            lines.append(to_fa_digits(f"فقط {_CATALOG_LIMIT} مورد اول نشان داده شده است؛ بقیه در وب‌پنل هستند."))
    except Exception as exc:  # noqa: BLE001 - the panel may be down; staff gets a safe message
        logger.warning("bot pg %s list failed", texts.kind, exc_info=True)
        lines.append(f"خطا: {_err_msg(exc)}")
    if callback.message:
        rows = [*_catalog_rows(texts, items, gate.staff or {}), [kb.back_button(None, PG_HUB_CALLBACK)]]
        await safe_edit_text(callback.message, "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data == PG_GROUPS_CALLBACK)
async def adm_pg_group_hint(
    callback: CallbackQuery, db_user: BotUser, session: AsyncSession | None = None,
    is_reseller_bot: bool = False, reseller_profile_id: int | None = None, reseller_owner_id: int | None = None,
) -> None:
    await _show_catalog(
        callback, session, db_user, _GROUPS, is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id, reseller_owner_id=reseller_owner_id,
    )


@router.callback_query(F.data == PG_TEMPLATES_CALLBACK)
async def adm_pg_template_hint(
    callback: CallbackQuery, db_user: BotUser, session: AsyncSession | None = None,
    is_reseller_bot: bool = False, reseller_profile_id: int | None = None, reseller_owner_id: int | None = None,
) -> None:
    await _show_catalog(
        callback, session, db_user, _TEMPLATES, is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id, reseller_owner_id=reseller_owner_id,
    )

# ----- list / search -----

@router.callback_query(F.data == "adm:pg:users")
@router.callback_query(F.data == "adm:pg:users:clear")
async def pg_users_list(
    callback: CallbackQuery,
    state: FSMContext,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="list",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    await callback.answer()
    await state.update_data({"pg_list_q": None, "pg_list_page": 0, "pg_list_sort": None, FILTER_KEY: None})
    if callback.message:
        await _render_users_list(callback.message, page=0, query=None, gate=gate)

@router.callback_query(F.data.startswith("adm:pg:users:p:"))
async def pg_users_page(
    callback: CallbackQuery,
    state: FSMContext,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="list",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    parsed = parse_page_callback(callback.data)
    if parsed is None:
        await callback.answer("صفحه نامعتبر", show_alert=True)
        return
    page, sort = parsed
    await callback.answer()
    data = await state.get_data()
    query = data.get("pg_list_q")
    await state.update_data(pg_list_page=page, pg_list_sort=sort)
    if callback.message:
        await _render_users_list(
            callback.message, page=page, query=query, gate=gate, sort=sort, filters=data.get(FILTER_KEY)
        )

@router.callback_query(F.data == "adm:pg:search")
async def pg_search_start(
    callback: CallbackQuery,
    state: FSMContext,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="search",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    await callback.answer()
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=(
            "نام کاربری پاسارگارد را برای جستجو بفرستید:\n"
            "(بخشی از نام هم کافی است)"
        ),
        cancel_code="adm_pg_u",
        return_to="adm:pg:users",
        fsm_state=PgUserStates.search,
        edit=True,
    )

@router.message(PgUserStates.search)
async def pg_search_query(
    message: Message,
    state: FSMContext,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    from app.services.bot_pg_user_authz import lookup_scoped_pg_user_by_username

    gate = await _pg_user_gate(
        db_user,
        action="search",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        message=message,
    )
    if not gate.allowed:
        await state.clear()
        return
    if kb.is_cancel_text(message.text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await state.clear()
        await message.answer(feedback.CANCELLED)
        return
    q = (message.text or "").strip()
    if not q:
        await message.answer("نام کاربری را به‌صورت متن بفرستید.")
        return
    await state.set_state(None)
    await state.update_data(pg_list_q=q, pg_list_page=0)
    exact = await lookup_scoped_pg_user_by_username(gate, q)
    if exact is not None and exact.get("id") is not None:
        await state.clear()
        await _show_user_card(message, int(exact["id"]), edit=False, user=exact, staff=gate.staff)
        return
    data = await state.get_data()
    sort = parse_pg_user_sort(data.get("pg_list_sort"))
    await _render_users_list(message, page=0, query=q, edit=False, gate=gate, sort=sort, filters=data.get(FILTER_KEY))

# ----- user detail + actions -----

# ``pgx:u:<id>`` was «امکانات بیشتر» on earlier cards; its buttons are on the card itself now.
@router.callback_query(F.data.regexp(r"^(adm:pg|pgx):u:\d+$"))
async def pg_user_detail(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    """PG user card (read) via OrgPrincipal + AuthzContext."""
    gate = await _pg_user_gate(
        db_user,
        action="read",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
        callback_data=user_card(int(callback.data.rpartition(":")[2])),
    )
    if not gate.allowed:
        return
    await callback.answer()
    uid = int(gate.pg_user["id"]) if gate.pg_user and gate.pg_user.get("id") is not None else 0
    if callback.message and uid:
        await _show_user_card(callback.message, uid, user=gate.pg_user, staff=gate.staff)

@router.callback_query(F.data.regexp(r"^adm:pg:u:\d+:link$"))
async def pg_user_link(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="read",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    uid = int(gate.pg_user["id"]) if gate.pg_user and gate.pg_user.get("id") is not None else 0
    user = gate.pg_user or {}
    url = user_subscription_url(user if isinstance(user, dict) else None)
    if not url:
        await callback.answer("لینک یافت نشد", show_alert=True)
        return
    await callback.answer()
    uname = user.get("username") if isinstance(user, dict) else ""
    with keep_sent():  # the link is copied from here later
        await callback.message.answer(
            format_message(
                "🔗 لینک اشتراک",
                f"کاربر: <code>{html.escape(str(uname or uid))}</code>\n\n<code>{html.escape(url)}</code>",
            ),
            reply_markup=user_card_markup({**user, "id": uid}, gate.staff),
        )

PG_ACTION_LABELS = {
    "pg_user_disable": "علت غیرفعال‌سازی",
    "pg_user_enable": "علت فعال‌سازی",
    "pg_user_reset_usage": "علت ریست مصرف",
    "pg_user_revoke_sub": "علت ابطال اشتراک",
    "pg_user_delete": "علت حذف کاربر",
}


async def _pg_notice_targets(session: AsyncSession | None, owner_id: int | None, uid: int) -> list[NoticeTarget]:
    return [] if session is None else await pg_user_targets_for_shop(session, owner_id, pg_user_id=uid)


async def _finish_reasoned_pg_action(
    session: AsyncSession | None,
    db_user: BotUser,
    *,
    owner_id: int | None,
    uid: int,
    action: str,
    reason: str,
    targets: list[NoticeTarget],
) -> None:
    """Staff log record and customer notice once the panel operation succeeded."""
    if session is None:
        return
    await log_and_notify(
        session,
        bot_actor(db_user, shop_id=owner_id),
        action=action,
        target_type="pg_user",
        target_id=uid,
        reason=reason,
        targets=targets,
    )


async def _show_result(callback: CallbackQuery, gate: Any, uid: int, answered: Any, *, notice: str) -> None:
    """The card after an action: the user the panel answered with, else the one checked before it."""
    user = answered if isinstance(answered, dict) and answered.get("id") is not None else gate.pg_user
    if callback.message:
        await _show_user_card(callback.message, uid, notice=notice, user=user, staff=gate.staff)


@router.callback_query(F.data.startswith("adm:pg:reset:"))
async def pg_reset(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
    state: FSMContext | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="reset",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    uid = int(gate.pg_user["id"]) if gate.pg_user and gate.pg_user.get("id") is not None else 0
    reason = await take_reason(state, callback)
    if reason is None:
        await ask_reason(callback, state, label="علت ریست مصرف")
        return
    targets = await _pg_notice_targets(session, reseller_owner_id, uid)
    try:
        user = await reset_with_charge(
            session, gate.staff, pg=gate.pg_client, pg_user_id=uid, now_ts=int(time.time())
        )
        await _finish_reasoned_pg_action(
            session, db_user, owner_id=reseller_owner_id, uid=uid, action="pg_user_reset_usage", reason=reason, targets=targets
        )
        await callback.answer("ریست شد ✅", show_alert=True)
        await _show_result(callback, gate, uid, user, notice="♻️ حجم ریست شد")
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)

@router.callback_query(F.data.startswith("adm:pg:dis:"))
async def pg_dis(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
    state: FSMContext | None = None,
):
    """PG user disable via OrgPrincipal + AuthzContext."""
    gate = await _pg_user_gate(
        db_user,
        action="disable",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    uid = int(gate.pg_user["id"]) if gate.pg_user and gate.pg_user.get("id") is not None else 0
    reason = await take_reason(state, callback)
    if reason is None:
        await ask_reason(callback, state, label="علت غیرفعال‌سازی")
        return
    targets = await _pg_notice_targets(session, reseller_owner_id, uid)
    try:
        user = await gate.pg_client.set_disabled_by_id(uid, True)
        if session is not None:
            await close_freezes_of_pg_user(session, uid)
        await _finish_reasoned_pg_action(
            session, db_user, owner_id=reseller_owner_id, uid=uid, action="pg_user_disable", reason=reason, targets=targets
        )
        await callback.answer("غیرفعال شد", show_alert=True)
        await _show_result(callback, gate, uid, user, notice="🚫 کاربر غیرفعال شد")
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)

@router.callback_query(F.data.startswith("adm:pg:en:"))
async def pg_en(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
    state: FSMContext | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="enable",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    uid = int(gate.pg_user["id"]) if gate.pg_user and gate.pg_user.get("id") is not None else 0
    if session is not None and await held_pg_user_ids(session, [uid]):
        await callback.answer(STAFF_HELD_REFUSAL, show_alert=True)
        return
    reason = await take_reason(state, callback)
    if reason is None:
        await ask_reason(callback, state, label="علت فعال‌سازی")
        return
    targets = await _pg_notice_targets(session, reseller_owner_id, uid)
    try:
        user = await gate.pg_client.set_disabled_by_id(uid, False)
        await _finish_reasoned_pg_action(
            session, db_user, owner_id=reseller_owner_id, uid=uid, action="pg_user_enable", reason=reason, targets=targets
        )
        await callback.answer("فعال شد", show_alert=True)
        await _show_result(callback, gate, uid, user, notice="✅ کاربر فعال شد")
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)

@router.callback_query(F.data.startswith("adm:pg:rev:"))
async def pg_rev(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
    state: FSMContext | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="revoke",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    uid = int(gate.pg_user["id"]) if gate.pg_user and gate.pg_user.get("id") is not None else 0
    reason = await take_reason(state, callback)
    if reason is None:
        await ask_reason(callback, state, label="علت ابطال اشتراک")
        return
    targets = await _pg_notice_targets(session, reseller_owner_id, uid)
    try:
        user = await gate.pg_client.revoke_sub_by_id(uid)
        await store_revoked_link(
            session, gate.pg_client, pg_user_id=uid, revoke_response=user, scope=LinkScope.for_owner(reseller_owner_id)
        )
        await _finish_reasoned_pg_action(
            session, db_user, owner_id=reseller_owner_id, uid=uid, action="pg_user_revoke_sub", reason=reason, targets=targets
        )
        await callback.answer("ساب باطل شد", show_alert=True)
        await _show_result(callback, gate, uid, user, notice="🔏 سابسکریپشن باطل شد")
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)

@router.callback_query(F.data.regexp(r"^adm:pg:u:\d+:delask$"))
async def pg_user_del_ask(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="delete",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    uid = int(gate.pg_user["id"]) if gate.pg_user and gate.pg_user.get("id") is not None else 0
    await callback.answer()
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🗑 بله، حذف شود", callback_data=f"adm:pg:u:{uid}:del"),
                InlineKeyboardButton(text="انصراف", callback_data=f"adm:pg:u:{uid}"),
            ]
        ]
    )
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("⚠️ حذف کاربر", f"کاربر #{uid} برای همیشه حذف شود؟"),
            reply_markup=markup,
        )

@router.callback_query(F.data.regexp(r"^adm:pg:u:\d+:del$"))
async def pg_user_del(
    callback: CallbackQuery,
    state: FSMContext,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_user_gate(
        db_user,
        action="delete",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    uid = int(gate.pg_user["id"]) if gate.pg_user and gate.pg_user.get("id") is not None else 0
    reason = await take_reason(state, callback)
    if reason is None:
        await ask_reason(callback, state, label="علت حذف کاربر")
        return
    targets = await _pg_notice_targets(session, reseller_owner_id, uid)
    try:
        from app.services.bot_user_admin import (
            detach_local_services_for_pg_user,
            ensure_pg_user_removed_or_absent,
        )

        await ensure_pg_user_removed_or_absent(
            gate.pg_client, uid, staff=None, allow_disable_fallback=False
        )
        if session is not None:
            await detach_local_services_for_pg_user(session, uid, commit=True)
        await _finish_reasoned_pg_action(
            session, db_user, owner_id=reseller_owner_id, uid=uid, action="pg_user_delete", reason=reason, targets=targets
        )
        await callback.answer(feedback.DELETED, show_alert=True)
        list_gate = await _pg_user_gate(
            db_user,
            action="list",
            session=session,
            is_reseller_bot=is_reseller_bot,
            reseller_profile_id=reseller_profile_id,
            reseller_owner_id=reseller_owner_id,
            callback=callback,
            notify=False,
        )
        data = await state.get_data()
        if callback.message and list_gate.allowed:
            await _render_users_list(
                callback.message,
                page=int(data.get("pg_list_page") or 0),
                query=data.get("pg_list_q"),
                gate=list_gate,
                sort=parse_pg_user_sort(data.get("pg_list_sort")),
                filters=data.get(FILTER_KEY),
            )
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)
