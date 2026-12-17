"""Bot manage parity for PlanCategory + ServiceAddonPack (web /plans modals).

Shop-scoped via ``plan_categories`` / ``service_addons`` owned helpers —
platform Owner writes ``owner_reseller_id IS NULL``; reseller shop bots write
only their catalog. Reply-keyboard entry points live under plans hubs.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.nav_input import CLEAR_ANSWER, finish_text_step
from app.bot import keyboards as kb
from app.bot.auth import resolve_bot_principal_bridge
from app.bot.plan_catalog_entries import AUDIENCE_PLAN_LISTS, OPEN_ADDONS_CALLBACK, OPEN_CATEGORIES_PREFIX
from app.bot.tg_utils import parse_bot_float, parse_bot_int, safe_edit_text
from app.db.models import BotUser
from app.services.rich_text import premium_text_from_message
from app.services.redact import user_safe_error
from app.services.shop_scope import ShopScopeError, is_platform_admin as staff_is_platform_admin
from app.services import bot_feedback_texts as feedback

EDIT_NAME_LABEL = "✏️ نام"
EDIT_DESCRIPTION_LABEL = "📝 توضیح"
EDIT_LABEL = "✏️ ویرایش"
DELETE_LABEL = "🗑 حذف"
TAP_TO_TOGGLE = "روی نام هر مورد بزنید تا روشن یا خاموش شود."
CATEGORY_LIST_TEXT = f"🏷 <b>برچسب دسته</b>\n{TAP_TO_TOGGLE}"
ADDON_LIST_TEXT = f"⏱ <b>بسته حجم / زمان</b>\n{TAP_TO_TOGGLE}"
router = Router(name="plan_catalog_manage")


CATEGORY_DESCRIPTION_LIMIT = 255
CLEAR_DESCRIPTION_TOKEN = "-"
# Without a plan list to return to (older buttons, shop bots) «بازگشت» opens the plans hub.
HUB_BACK_CALLBACK = "pcm:back"
AUDIENCE_KEY = "_pcm_audience"
LIST_KEY = "_pcm_list"
_KEEP = object()


class PlanCatalogStates(StatesGroup):
    cat_name = State()
    cat_audience = State()
    cat_edit_name = State()
    cat_edit_desc = State()
    addon_name = State()
    addon_kind = State()
    addon_amount = State()
    addon_price = State()
    addon_edit_field = State()


async def resolve_catalog_staff(
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> dict | None:
    """Staff dict for catalog writes — fail closed when scope/perm missing."""
    if is_reseller_bot:
        from app.services.reseller_access import load_reseller_actor
        from app.services.resellers import has_bot_perm

        owner_id, profile = await load_reseller_actor(
            session,
            db_user,
            is_reseller_bot=True,
            reseller_owner_id=reseller_owner_id,
        )
        if not owner_id or not profile or not has_bot_perm(profile, "plans"):
            return None
        bridge = await resolve_bot_principal_bridge(
            session,
            db_user,
            is_reseller_bot=True,
            reseller_owner_id=reseller_owner_id,
        )
        if bridge and bridge.staff:
            return bridge.staff
        # Fail closed fallback: shop-scoped staff without Principal bridge.
        return {
            "role": "reseller",
            "bot_user_id": int(owner_id),
        }

    bridge = await resolve_bot_principal_bridge(
        session, db_user, is_reseller_bot=False
    )
    if not bridge or not bridge.staff or not staff_is_platform_admin(bridge.staff):
        return None
    return bridge.staff


async def _remember_surface(
    state: FSMContext,
    *,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> None:
    await state.update_data(
        _pcm_surface="reseller" if is_reseller_bot else "admin",
        _pcm_reseller_id=int(reseller_owner_id) if reseller_owner_id else None,
    )



async def _pcm_ui(
    session: AsyncSession,
    *,
    reseller_owner_id: int | None = None,
    state: FSMContext | None = None,
) -> dict:
    from app.services.users import get_all_settings

    rid = reseller_owner_id
    if rid is None and state is not None:
        data = await state.get_data()
        rid = data.get("_pcm_reseller_id")
    return await get_all_settings(session, reseller_id=int(rid) if rid else None)


async def _remember_entry(state: FSMContext, *, listed: str, audience: str | None | object) -> None:
    """Which list is open, and from which plan list (``_KEEP`` leaves the saved one)."""
    update: dict[str, object] = {LIST_KEY: listed}
    if audience is not _KEEP:
        update[AUDIENCE_KEY] = audience if audience in AUDIENCE_PLAN_LISTS else None
    await state.update_data(**update)


async def catalog_audience(state: FSMContext) -> str | None:
    """The owner's plan list this catalog was opened from; shop bots have one list, so none."""
    data = await state.get_data()
    if data.get("_pcm_surface") == "reseller":
        return None
    audience = data.get(AUDIENCE_KEY)
    return audience if audience in AUDIENCE_PLAN_LISTS else None


async def catalog_back(state: FSMContext) -> str:
    return AUDIENCE_PLAN_LISTS.get(await catalog_audience(state) or "", HUB_BACK_CALLBACK)


async def _listed_categories(session: AsyncSession, staff: dict, state: FSMContext) -> list:
    from app.services.plan_categories import list_categories

    return await list_categories(session, staff, active_only=False, audience=await catalog_audience(state))


async def _cat_markup(session: AsyncSession, staff: dict, state: FSMContext, ui: dict) -> InlineKeyboardMarkup:
    cats = await _listed_categories(session, staff, state)
    return _cat_list_markup(cats, ui=ui, back_callback=await catalog_back(state))


async def _addon_markup(session: AsyncSession, staff: dict, state: FSMContext, ui: dict) -> InlineKeyboardMarkup:
    from app.services.service_addons import list_packs

    packs = await list_packs(session, staff, active_only=False)
    return _addon_list_markup(packs, ui=ui, back_callback=await catalog_back(state))


def _cat_list_markup(
    cats,
    *,
    ui: dict | None = None,
    back_callback: str = "pcm:back",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    # The name on a row of its own so it is never cut off; its actions under it, with words.
    for c in cats[:25]:
        mark = "✅" if c.is_active else "⏸"
        name = (getattr(c, "name", None) or "").strip() or "دسته"
        rows.append(
            [
                kb._ikb(
                    f"{mark} {name}"[:64],
                    callback_data=f"pcm:cat:tog:{c.id}",
                    icon_custom_emoji_id=getattr(c, "icon_custom_emoji_id", None),
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(text=EDIT_NAME_LABEL, callback_data=f"pcm:cat:edit:{c.id}"),
                InlineKeyboardButton(text=EDIT_DESCRIPTION_LABEL, callback_data=f"pcm:cat:desc:{c.id}"),
                InlineKeyboardButton(text=DELETE_LABEL, callback_data=f"pcm:cat:del:{c.id}"),
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="➕ دسته جدید", callback_data="pcm:cat:add")]
    )
    rows.append(
        [InlineKeyboardButton(text="🔄 تازه‌سازی", callback_data="pcm:cat:list")]
    )
    rows.append(
        [
            kb._ikb(
                kb._label_or(ui, "btn_back", "بازگشت"),
                callback_data=back_callback,
                ui=ui,
                label_key="btn_back",
                style_id="back",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _addon_list_markup(
    packs,
    *,
    ui: dict | None = None,
    back_callback: str = "pcm:back",
) -> InlineKeyboardMarkup:
    from app.services.service_addons import amount_label, kind_label

    rows: list[list[InlineKeyboardButton]] = []
    for p in packs[:25]:
        mark = "✅" if p.is_active else "⏸"
        label = f"{mark} {p.name} · {kind_label(p.kind)} {amount_label(p)}"
        rows.append([InlineKeyboardButton(text=label[:64], callback_data=f"pcm:addon:tog:{p.id}")])
        rows.append(
            [
                InlineKeyboardButton(text=EDIT_LABEL, callback_data=f"pcm:addon:edit:{p.id}"),
                InlineKeyboardButton(text=DELETE_LABEL, callback_data=f"pcm:addon:del:{p.id}"),
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="➕ بسته جدید", callback_data="pcm:addon:add")]
    )
    rows.append(
        [InlineKeyboardButton(text="🔄 تازه‌سازی", callback_data="pcm:addon:list")]
    )
    rows.append(
        [
            kb._ikb(
                kb._label_or(ui, "btn_back", "بازگشت"),
                callback_data=back_callback,
                ui=ui,
                label_key="btn_back",
                style_id="back",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def open_categories_manage(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    audience: str | None | object = _KEEP,
) -> None:
    """The category labels; ``audience`` names the owner's plan list it was opened from."""
    from app.bot.nav_inline import present_inline_only
    from app.services.users import get_all_settings

    staff = await resolve_catalog_staff(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await message.answer("دسترسی مدیریت دسته ندارید.")
        return
    await _remember_surface(
        state, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    await _remember_entry(state, listed="cat", audience=audience)
    await state.set_state(None)
    cats = await _listed_categories(session, staff, state)
    body = (
        "هنوز برچسب دسته‌ای نیست."
        if not cats
        else f"تعداد: {len(cats)}\n{TAP_TO_TOGGLE}"
    )
    ui = await get_all_settings(
        session, reseller_id=int(reseller_owner_id) if reseller_owner_id else None
    )
    # Option B: one inline panel + lasting main KB (do not swap reply submenu).
    await present_inline_only(
        message,
        text=(
            "🏷 <b>برچسب دسته</b>\n"
            "روی پلن ثابت در فروشگاه نمایش داده می‌شود — نوع پلن جدا می‌ماند.\n\n"
            + body
        ),
        inline=_cat_list_markup(cats, ui=ui, back_callback=await catalog_back(state)),
    )


async def open_addons_manage(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    audience: str | None | object = _KEEP,
) -> None:
    """The add-on packs; ``audience`` names the owner's plan list it was opened from."""
    from app.bot.nav_inline import present_inline_only
    from app.services.service_addons import amount_label, kind_label, list_packs
    from app.services.users import get_all_settings

    staff = await resolve_catalog_staff(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await message.answer("دسترسی مدیریت بسته ندارید.")
        return
    await _remember_surface(
        state, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    await _remember_entry(state, listed="addon", audience=audience)
    await state.set_state(None)
    packs = await list_packs(session, staff, active_only=False)
    if not packs:
        body = "هنوز بسته‌ای نیست."
    else:
        lines = [
            f"• {html.escape(p.name)} — {kind_label(p.kind)} {amount_label(p)}"
            f" — {int(p.price):,} ت"
            for p in packs[:20]
        ]
        body = "\n".join(lines)
    ui = await get_all_settings(
        session, reseller_id=int(reseller_owner_id) if reseller_owner_id else None
    )
    await present_inline_only(
        message,
        text=(
            "⏱ <b>بسته حجم / زمان</b>\n"
            "مشتری بعد از خرید سرویس می‌تواند به همان سرویس اضافه کند.\n\n"
            + body
        ),
        inline=_addon_list_markup(packs, ui=ui, back_callback=await catalog_back(state)),
    )


@router.callback_query(F.data == HUB_BACK_CALLBACK)
async def pcm_back(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Inline Back from category/addon list → plans hub (lasting KB unchanged)."""
    await _remember_surface(
        state, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    await callback.answer()
    data = await state.get_data()
    surface_reseller = bool(is_reseller_bot or data.get("_pcm_surface") == "reseller")
    rid = reseller_owner_id if reseller_owner_id is not None else data.get("_pcm_reseller_id")
    if not callback.message:
        return
    if surface_reseller:
        from app.bot.handlers.reply_nav import open_reseller_plans_hub

        await open_reseller_plans_hub(
            callback.message,
            session,
            db_user,
            state,
            is_reseller_bot=True,
            reseller_owner_id=int(rid) if rid else None,
            push=False,
        )
        return
    from app.bot.handlers.reply_nav import open_admin_plans_hub

    await open_admin_plans_hub(
        callback.message,
        session,
        db_user,
        state,
        is_reseller_bot=False,
        push=False,
    )


@router.callback_query(F.data.in_({f"{OPEN_CATEGORIES_PREFIX}{audience}" for audience in AUDIENCE_PLAN_LISTS}))
async def pcm_open_audience_categories(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    """One audience's category labels, from that audience's plan list (owner only)."""
    await callback.answer()
    if not callback.message:
        return
    await open_categories_manage(
        callback.message,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        audience=(callback.data or "").removeprefix(OPEN_CATEGORIES_PREFIX),
    )


@router.callback_query(F.data == OPEN_ADDONS_CALLBACK)
async def pcm_open_user_addons(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    """The customers' add-on packs, from the user plan list (owner only)."""
    await callback.answer()
    if not callback.message:
        return
    await open_addons_manage(
        callback.message,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        audience="users",
    )


async def _ctx_from_callback(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> dict | None:
    await _remember_surface(
        state, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return await resolve_catalog_staff(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )


@router.callback_query(F.data == "pcm:cat:list")
async def pcm_cat_list(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await state.set_state(None)
    await callback.answer()
    if callback.message:
        await safe_edit_text(
            callback.message,
            CATEGORY_LIST_TEXT,
            reply_markup=await _cat_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)),
        )


@router.callback_query(F.data == "pcm:cat:add")
async def pcm_cat_add(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=(
            "نام برچسب دسته را بفرستید "
            "(می‌توانید اموجی پریمیوم تلگرام را هم در همین پیام بفرستید):"
        ),
        cancel_code="pcm_hub",
        fsm_state=PlanCatalogStates.cat_name,
        edit=True,
    )


@router.message(PlanCatalogStates.cat_name)
async def pcm_cat_name_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import (
        create_category,
        split_category_label_from_message,
    )
    from app.services.users import get_all_settings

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
        await state.set_state(None)
        await message.answer(
            feedback.CANCELLED,
        )
        return
    staff = await resolve_catalog_staff(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await state.clear()
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    name, icon_id = split_category_label_from_message(
        message.text, getattr(message, "entities", None)
    )
    if not name:
        await message.answer("نام خالی است.")
        return
    # Platform Owner can target users or resellers; shop bots always users. Opened from one
    # audience's plan list, the label belongs to that audience without asking.
    listed_audience = await catalog_audience(state)
    if staff_is_platform_admin(staff) and listed_audience is None:
        await state.update_data(
            _pcm_cat_name=name[:128],
            _pcm_cat_icon=icon_id,
        )
        await state.set_state(PlanCatalogStates.cat_audience)
        await message.answer(
            "مخاطب این برچسب؟",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="کاربران", callback_data="pcm:cat:aud:users"
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text="نمایندگان",
                            callback_data="pcm:cat:aud:resellers",
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text="انصراف", callback_data="pcm:cat:list"
                        )
                    ],
                ]
            ),
        )
        return
    try:
        cat = await create_category(
            session,
            staff,
            name=name,
            # create_category refuses the reseller audience to anyone but the platform owner.
            audience=listed_audience or "users",
            icon_custom_emoji_id=icon_id,
        )
    except (ShopScopeError, ValueError) as e:
        await message.answer(user_safe_error(e))
        return
    except Exception as e:
        await message.answer(f"خطا: {user_safe_error(e)}")
        return
    await state.set_state(None)
    ui = await get_all_settings(
        session, reseller_id=int(reseller_owner_id) if reseller_owner_id else None
    )
    await finish_text_step(
        message,
        state,
        text=f"✅ دسته «{html.escape(cat.name)}» ذخیره شد." + "\n\nدسته‌ها:",
        inline=await _cat_markup(session, staff, state, ui),
    )

@router.callback_query(
    F.data.startswith("pcm:cat:aud:"), PlanCatalogStates.cat_audience
)
async def pcm_cat_audience_save(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import create_category

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    parts = (callback.data or "").split(":")
    aud = parts[-1] if parts else "users"
    if aud not in {"users", "resellers"}:
        aud = "users"
    data = await state.get_data()
    name = str(data.get("_pcm_cat_name") or "").strip()
    icon_id = data.get("_pcm_cat_icon")
    if not name:
        await callback.answer("نام یافت نشد", show_alert=True)
        await state.set_state(None)
        return
    try:
        cat = await create_category(
            session,
            staff,
            name=name,
            audience=aud,
            icon_custom_emoji_id=icon_id,
        )
    except (ShopScopeError, ValueError) as e:
        await callback.answer(user_safe_error(e), show_alert=True)
        return
    except Exception as e:
        await callback.answer(user_safe_error(e), show_alert=True)
        return
    await state.set_state(None)
    await callback.answer()
    if callback.message:
        await safe_edit_text(
            callback.message,
            f"✅ دسته «{html.escape(cat.name)}» ذخیره شد.",
            reply_markup=await _cat_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)),
        )


@router.callback_query(F.data.startswith("pcm:cat:tog:"))
async def pcm_cat_toggle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import get_owned_category

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        cid = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    cat = await get_owned_category(session, cid, staff)
    if not cat:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    cat.is_active = not cat.is_active
    await session.commit()
    await callback.answer(feedback.SAVED)
    if callback.message:
        await safe_edit_text(
            callback.message,
            CATEGORY_LIST_TEXT,
            reply_markup=await _cat_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)),
        )


@router.callback_query(F.data.startswith("pcm:cat:del:"))
async def pcm_cat_delete(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import delete_category

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        cid = int(callback.data.rsplit(":", 1)[-1])
        await delete_category(session, staff, cid)
    except (ShopScopeError, ValueError) as e:
        await callback.answer(user_safe_error(e, limit=160), show_alert=True)
        return
    except Exception as e:
        await callback.answer(user_safe_error(e, limit=160), show_alert=True)
        return
    await callback.answer(feedback.DELETED)
    if callback.message:
        await safe_edit_text(
            callback.message,
            CATEGORY_LIST_TEXT,
            reply_markup=await _cat_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)),
        )


@router.callback_query(F.data.startswith("pcm:cat:edit:"))
async def pcm_cat_edit_ask(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import get_owned_category

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        cid = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    cat = await get_owned_category(session, cid, staff)
    if not cat:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await state.update_data(_pcm_edit_cat_id=cid)
    await callback.answer()
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=(
            f"نام جدید برای «{html.escape(cat.name)}» "
            "(اموجی پریمیوم در همین پیام ذخیره می‌شود؛ بدون اموجی = حذف آیکون):"
        ),
        cancel_code="pcm_hub",
        fsm_state=PlanCatalogStates.cat_edit_name,
        edit=True,
    )


@router.callback_query(F.data.startswith("pcm:cat:desc:"))
async def pcm_cat_desc_ask(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.nav_input import ask_text
    from app.services.plan_categories import get_owned_category

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        cid = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    cat = await get_owned_category(session, cid, staff)
    if not cat:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await state.update_data(_pcm_edit_cat_id=cid)
    await callback.answer()
    current = html.escape(cat.description or "—")
    await ask_text(
        callback,
        state,
        prompt=(
            f"توضیح «{html.escape(cat.name)}» که زیر لیست دسته‌ها به مشتری نمایش داده می‌شود.\n"
            f"فعلی: {current}\n"
            f"توضیح جدید را بفرستید (حداکثر {CATEGORY_DESCRIPTION_LIMIT} کاراکتر)، یا «🗑 پاک کردن» را بزنید:"
        ),
        cancel_code="pcm_hub",
        fsm_state=PlanCatalogStates.cat_edit_desc,
        edit=True,
        quick=(CLEAR_ANSWER,),
    )


@router.message(PlanCatalogStates.cat_edit_desc)
async def pcm_cat_desc_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import update_category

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
        await state.set_state(None)
        await message.answer(feedback.CANCELLED)
        return
    staff = await resolve_catalog_staff(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    data = await state.get_data()
    cid = int(data.get("_pcm_edit_cat_id") or 0)
    if not staff or not cid:
        await state.clear()
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    text, premium = premium_text_from_message(message.text, message.entities)
    if text == CLEAR_DESCRIPTION_TOKEN:
        text, premium = "", None
    try:
        await update_category(session, staff, cid, description=text, description_rich=premium)
    except (ShopScopeError, ValueError) as e:
        await message.answer(user_safe_error(e))
        return
    await state.set_state(None)
    await finish_text_step(
        message,
        state,
        text=feedback.SAVED_CHECK + "\n\nدسته‌ها:",
        inline=await _cat_markup(
            session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)
        ),
    )


@router.message(PlanCatalogStates.cat_edit_name)
async def pcm_cat_edit_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import (
        split_category_label_from_message,
        update_category,
    )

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
        await state.set_state(None)
        await message.answer(
            feedback.CANCELLED,
        )
        return
    staff = await resolve_catalog_staff(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    data = await state.get_data()
    cid = int(data.get("_pcm_edit_cat_id") or 0)
    if not staff or not cid:
        await state.clear()
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    name, icon_id = split_category_label_from_message(
        message.text, getattr(message, "entities", None)
    )
    if not name:
        await message.answer("نام خالی است.")
        return
    try:
        await update_category(
            session,
            staff,
            cid,
            name=name,
            icon_custom_emoji_id=icon_id,
        )
    except (ShopScopeError, ValueError) as e:
        await message.answer(user_safe_error(e))
        return
    except Exception as e:
        await message.answer(f"خطا: {user_safe_error(e)}")
        return
    await state.set_state(None)
    await finish_text_step(
        message,
        state,
        text=feedback.SAVED_CHECK + "\n\nدسته‌ها:",
        inline=await _cat_markup(
            session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)
        ),
    )

@router.callback_query(F.data == "pcm:addon:list")
async def pcm_addon_list(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await state.set_state(None)
    await callback.answer()
    if callback.message:
        await safe_edit_text(
            callback.message,
            ADDON_LIST_TEXT,
            reply_markup=await _addon_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)),
        )


@router.callback_query(F.data == "pcm:addon:add")
async def pcm_addon_add(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt="نام بسته را بفرستید:",
        cancel_code="pcm_hub",
        fsm_state=PlanCatalogStates.addon_name,
        edit=True,
    )


@router.message(PlanCatalogStates.addon_name)
async def pcm_addon_name(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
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
        await state.set_state(None)
        await message.answer(
            feedback.CANCELLED,
        )
        return
    name = (message.text or "").strip()
    if not name:
        await message.answer(feedback.NAME_REQUIRED)
        return
    await state.update_data(_pcm_addon_name=name[:128])
    await state.set_state(PlanCatalogStates.addon_kind)
    await message.answer(
        "نوع بسته را انتخاب کنید:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="📦 حجم (گیگ)", callback_data="pcm:addon:kind:volume"
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="⏱ زمان (روز)", callback_data="pcm:addon:kind:duration"
                    )
                ],
                [InlineKeyboardButton(text="❌ انصراف", callback_data="pcm:addon:list")],
            ]
        ),
    )


@router.callback_query(F.data.startswith("pcm:addon:kind:"), PlanCatalogStates.addon_kind)
async def pcm_addon_kind(
    callback: CallbackQuery,
    state: FSMContext,
):
    kind = callback.data.rsplit(":", 1)[-1]
    if kind not in {"volume", "duration"}:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await state.update_data(_pcm_addon_kind=kind)
    await state.set_state(PlanCatalogStates.addon_amount)
    await callback.answer()
    ask = "مقدار به گیگ را بفرستید:" if kind == "volume" else "تعداد روز را بفرستید:"
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=ask,
        cancel_code="pcm_hub",
        fsm_state=PlanCatalogStates.addon_amount,
        edit=True,
    )


@router.message(PlanCatalogStates.addon_amount)
async def pcm_addon_amount(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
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
        await state.set_state(None)
        await message.answer(
            feedback.CANCELLED,
        )
        return
    data = await state.get_data()
    kind = data.get("_pcm_addon_kind") or "volume"
    try:
        if kind == "duration":
            amount = float(max(1, parse_bot_int(message.text)))
        else:
            amount = parse_bot_float(message.text)
            if amount <= 0:
                raise ValueError("amount")
    except ValueError:
        await message.answer(feedback.ENTER_VALID_NUMBER)
        return
    await state.update_data(_pcm_addon_amount=amount)
    from app.bot.nav_input import ask_text

    await ask_text(
        message,
        state,
        prompt=feedback.ENTER_PRICE_TOMAN,
        cancel_code="pcm_hub",
        fsm_state=PlanCatalogStates.addon_price,
        edit=False,
    )


@router.message(PlanCatalogStates.addon_price)
async def pcm_addon_price_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.service_addons import create_pack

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
        await state.set_state(None)
        await message.answer(
            feedback.CANCELLED,
        )
        return
    try:
        price = max(0, parse_bot_int(message.text))
    except ValueError:
        await message.answer(feedback.ENTER_VALID_NUMBER)
        return
    staff = await resolve_catalog_staff(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    data = await state.get_data()
    if not staff:
        await state.clear()
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    try:
        pack = await create_pack(
            session,
            staff,
            name=str(data.get("_pcm_addon_name") or "بسته"),
            kind=str(data.get("_pcm_addon_kind") or "volume"),
            amount=float(data.get("_pcm_addon_amount") or 1),
            price=price,
        )
    except (ShopScopeError, ValueError) as e:
        await message.answer(user_safe_error(e))
        return
    except Exception as e:
        await message.answer(f"خطا: {user_safe_error(e)}")
        return
    await state.set_state(None)
    await finish_text_step(message, state, text=f"✅ بسته «{html.escape(pack.name)}» ذخیره شد." + "\n\nبسته‌ها:", inline=await _addon_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)))


@router.callback_query(F.data.startswith("pcm:addon:tog:"))
async def pcm_addon_toggle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.service_addons import get_owned_pack

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        pid = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    pack = await get_owned_pack(session, pid, staff)
    if not pack:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    pack.is_active = not pack.is_active
    await session.commit()
    await callback.answer(feedback.SAVED)
    if callback.message:
        await safe_edit_text(
            callback.message,
            ADDON_LIST_TEXT,
            reply_markup=await _addon_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)),
        )


@router.callback_query(F.data.startswith("pcm:addon:del:"))
async def pcm_addon_delete(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.service_addons import delete_pack

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        pid = int(callback.data.rsplit(":", 1)[-1])
        await delete_pack(session, staff, pid)
    except (ShopScopeError, ValueError) as e:
        await callback.answer(user_safe_error(e, limit=160), show_alert=True)
        return
    except Exception as e:
        await callback.answer(user_safe_error(e, limit=160), show_alert=True)
        return
    await callback.answer(feedback.DELETED)
    if callback.message:
        await safe_edit_text(
            callback.message,
            ADDON_LIST_TEXT,
            reply_markup=await _addon_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)),
        )


@router.callback_query(F.data.startswith("pcm:addon:edit:"))
async def pcm_addon_edit_ask(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.service_addons import get_owned_pack

    staff = await _ctx_from_callback(
        callback,
        session,
        db_user,
        state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        pid = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    pack = await get_owned_pack(session, pid, staff)
    if not pack:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await state.set_state(PlanCatalogStates.addon_edit_field)
    await state.update_data(_pcm_edit_addon_id=pid, _pcm_edit_addon_field="name")
    await callback.answer()
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=(
            f"نام جدید برای «{html.escape(pack.name)}» "
            f"(یا همان نام را بفرستید؛ بعد مقدار و قیمت پرسیده می‌شود):"
        ),
        cancel_code="pcm_hub",
        fsm_state=PlanCatalogStates.addon_edit_field,
        edit=True,
    )


@router.message(PlanCatalogStates.addon_edit_field)
async def pcm_addon_edit_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.service_addons import (
        get_owned_pack,
        update_pack,
    )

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
        await state.set_state(None)
        await message.answer(
            feedback.CANCELLED,
        )
        return
    staff = await resolve_catalog_staff(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    data = await state.get_data()
    pid = int(data.get("_pcm_edit_addon_id") or 0)
    field = data.get("_pcm_edit_addon_field") or "name"
    if not staff or not pid:
        await state.clear()
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    pack = await get_owned_pack(session, pid, staff)
    if not pack:
        await state.clear()
        await message.answer("یافت نشد.")
        return
    text = (message.text or "").strip()
    try:
        if field == "name":
            if not text:
                await message.answer(feedback.NAME_REQUIRED)
                return
            await state.update_data(
                _pcm_edit_addon_name=text[:128],
                _pcm_edit_addon_field="amount",
            )
            ask = (
                "مقدار به گیگ:"
                if pack.kind == "volume"
                else "تعداد روز:"
            )
            from app.bot.nav_input import ask_text

            await ask_text(
                message,
                state,
                prompt=f"{ask} (فعلی: {pack.amount:g})",
                cancel_code="pcm_hub",
                fsm_state=PlanCatalogStates.addon_edit_field,
                edit=False,
            )
            return
        if field == "amount":
            if pack.kind == "duration":
                amount = float(max(1, parse_bot_int(text)))
            else:
                amount = parse_bot_float(text)
                if amount <= 0:
                    raise ValueError("amount")
            await state.update_data(
                _pcm_edit_addon_amount=amount,
                _pcm_edit_addon_field="price",
            )
            from app.bot.nav_input import ask_text

            await ask_text(
                message,
                state,
                prompt=f"قیمت تومان (فعلی: {int(pack.price):,}):",
                cancel_code="pcm_hub",
                fsm_state=PlanCatalogStates.addon_edit_field,
                edit=False,
            )
            return
        # field == price → commit
        price = max(0, parse_bot_int(text))
        await update_pack(
            session,
            staff,
            pid,
            name=str(data.get("_pcm_edit_addon_name") or pack.name),
            amount=float(data.get("_pcm_edit_addon_amount") or pack.amount),
            price=price,
        )
    except (ShopScopeError, ValueError) as e:
        await message.answer(user_safe_error(e))
        return
    except Exception as e:
        await message.answer(f"خطا: {user_safe_error(e)}")
        return
    await state.set_state(None)
    await finish_text_step(message, state, text=feedback.SAVED_CHECK + "\n\nبسته‌ها:", inline=await _addon_markup(session, staff, state, await _pcm_ui(session, reseller_owner_id=reseller_owner_id, state=state)))
