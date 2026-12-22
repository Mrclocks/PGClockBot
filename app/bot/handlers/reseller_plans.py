"""Reseller sales-plan management via Telegram bot."""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.list_pages import page_number
from app.bot.nav_input import CLEAR_ANSWER, UNLIMITED_ANSWER
from app.bot.handlers.plan_extra_offer_bot import open_offer_row
from app.bot.handlers.plan_start_bot import open_start_row
from app.bot.handlers.shop_plan_fields import basic_field_rows, shop_quota_staff
from app.bot.tg_utils import parse_bot_float, safe_edit_text
from app.db.models import BotUser, Plan, ResellerProfile
from app.services.catalog_descriptions import description_html
from app.services.rich_text import premium_text_from_message
from app.services.plan_panel_groups import (
    PANEL_GROUPS_LABEL,
    apply_plan_group_target,
    panel_groups_offered,
    resolve_plan_group_target,
)
from app.services.plan_hwid import (
    BOT_DEVICE_PROMPT,
    change_plan_device_limit,
    device_limit_from_bot_text,
    plan_device_status,
)
from app.services.plan_start import plan_start_status
from app.services.renewal_carry import CARRY_CODES, carry_button_text, carry_status_text, toggle_plan_carry
from app.services.plans_catalog import (
    load_pg_plan_options,
    plan_template_denial,
    role_requires_template,
)
from app.services.resellers import has_bot_perm
from app.services.users import get_all_settings
from app.services import bot_feedback_texts as feedback
import logging

logger = logging.getLogger(__name__)

# A shop plan description is shown under the plan in the bot; longer text is cut when saved.
PLAN_DESCRIPTION_LIMIT = 1000

# The shop plans screen: add / catalog actions and the plan list.
PLANS_SCREEN = "res:plans"

router = Router(name="reseller_plans")


class ResellerPlanStates(StatesGroup):
    name = State()
    price = State()
    days = State()
    gb = State()
    category = State()
    mode = State()
    edit_description = State()
    edit_hwid = State()


async def _actor(
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> tuple[int | None, ResellerProfile | None]:
    from app.services.reseller_access import load_reseller_actor

    return await load_reseller_actor(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )


async def _staff_ctx(profile: ResellerProfile, session: AsyncSession) -> dict:
    from app.services.pg_access import map_pg_role_writes, resolve_reseller_pg_features, role_access_limits

    pg_client = None
    try:
        from app.services.pasarguard import get_pg_for_reseller

        pg_client = await get_pg_for_reseller(session, int(profile.user_id))
    except Exception:
        pg_client = None
    if pg_client is None:
        return {
            "role": "reseller",
            "bot_user_id": profile.user_id,
            "pg_permissions": [],
            "pg_access": role_access_limits(None),
            "pg_writes": map_pg_role_writes(None),
        }
    pg_permissions, pg_role = await resolve_reseller_pg_features(
        profile.pg_role_id, client=pg_client
    )
    return {
        "role": "reseller",
        "bot_user_id": profile.user_id,
        "pg_permissions": pg_permissions,
        "pg_access": role_access_limits(pg_role),
        "pg_writes": map_pg_role_writes(pg_role),
    }


async def _plans_kb(
    session: AsyncSession, plans: list[Plan], *, reseller_id: int | None = None
) -> InlineKeyboardMarkup:
    """The shop's plan rows, with «بازگشت» to the plans screen (add / catalog actions)."""
    from app.bot.keyboards import reseller_plans_list_keyboard
    from app.bot.nav_inline import with_inline_back

    ui = await get_all_settings(session, reseller_id=reseller_id)
    return with_inline_back(reseller_plans_list_keyboard(plans, ui), ui, PLANS_SCREEN)


def _plan_item_kb(plan: Plan) -> InlineKeyboardMarkup:
    """One plan's actions; «بازگشت» returns to the plans screen."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="خاموش" if plan.is_active else "روشن",
                    callback_data=f"res:plan:tog:{plan.id}",
                ),
                InlineKeyboardButton(text="🗑 حذف", callback_data=f"res:plan:del:{plan.id}"),
            ],
            *basic_field_rows(plan),
            open_offer_row(plan),
            *[
                [InlineKeyboardButton(text=carry_button_text(plan, kind), callback_data=f"res:plan:carry:{code}:{plan.id}")]
                for code, kind in CARRY_CODES.items()
            ],
            [InlineKeyboardButton(text="✏️ توضیح", callback_data=f"res:plan:desc:{plan.id}")],
            [InlineKeyboardButton(text="📱 سقف دستگاه", callback_data=f"res:plan:hwid:{plan.id}")],
            open_start_row(plan),
            [
                InlineKeyboardButton(
                    text="🏷 برچسب دسته",
                    callback_data=f"res:plan:catpick:{plan.id}",
                )
            ],
            [kb.back_button(None, PLANS_SCREEN)],
        ]
    )


async def _list_plans(session: AsyncSession, owner_id: int) -> list[Plan]:
    result = await session.execute(
        select(Plan)
        .where(Plan.owner_reseller_id == owner_id, Plan.is_trial.is_(False))
        .order_by(Plan.sort_order, Plan.id)
    )
    return list(result.scalars().all())


def _plan_text(plan: Plan, *, category_name: str | None = None) -> str:
    gb = f"{plan.data_limit_gb:g} گیگابایت" if plan.data_limit_gb is not None else "نامحدود"
    src = (
        f"تمپلیت #{plan.pg_template_id}"
        if plan.pg_template_id
        else (f"گروه {plan.pg_group_ids}" if plan.pg_group_ids else (PANEL_GROUPS_LABEL if plan.pg_panel_groups else "—"))
    )
    cat = category_name or "—"
    description = description_html(plan, limit=None) or "—"
    return (
        f"💎 <b>{html.escape(plan.name)}</b>\n"
        f"قیمت: {plan.price:,} تومان\n"
        f"مدت: {plan.duration_days} روز · حجم: {gb}\n"
        f"برچسب دسته: {cat}\n"
        f"توضیح: {description}\n"
        f"مانده در تمدید: {carry_status_text(plan)}\n"
        f"سقف دستگاه: {plan_device_status(plan)}\n"
        f"شروع زمان سرویس: {plan_start_status(plan)}\n"
        f"پاسارگارد: {src}\n"
        f"وضعیت: {'فعال' if plan.is_active else 'خاموش'}"
    )


async def _plan_text_for(session: AsyncSession, plan: Plan) -> str:
    cat_name = None
    if plan.category_id:
        from app.db.models import PlanCategory

        cat = await session.get(PlanCategory, int(plan.category_id))
        if cat:
            cat_name = cat.name
            if not cat.is_active:
                cat_name = f"{cat_name} (خاموش)"
    return _plan_text(plan, category_name=cat_name)


async def _cancel_to_plans(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> None:
    """Typed cancel inside the new-plan form: back to the plans screen the form started from."""
    from app.bot.handlers.reply_nav import open_reseller_plans_hub  # reply_nav imports this module

    await state.clear()
    await open_reseller_plans_hub(
        message, session, db_user, state, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id, push=False
    )


# «res:plan:webhint» opened a web-panel card on older messages; it opens the plan list now.
@router.callback_query(F.data.in_({"res:plans", "res:plan:webhint"}) | F.data.startswith("res:plans:p:"))
async def res_plans(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer("به بخش پلن‌ها دسترسی ندارید", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    if callback.message:
        # The plans screen with its add/catalog buttons, the list page and «بازگشت».
        from app.bot.handlers.reply_nav import open_reseller_plans_hub  # reply_nav imports this module

        await open_reseller_plans_hub(
            callback.message,
            session,
            db_user,
            state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            push=False,
            page_index=page_number(callback.data),
        )


@router.callback_query(F.data.startswith("res:plan:view:"))
async def res_plan_view(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    plan = await session.get(Plan, int(callback.data.split(":")[-1]))
    if not plan or plan.owner_reseller_id != owner_id:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await safe_edit_text(
            callback.message,
            await _plan_text_for(session, plan),
            reply_markup=_plan_item_kb(plan),
        )


@router.callback_query(F.data.startswith("res:plan:desc:"))
async def res_plan_description_ask(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.nav_input import ask_text

    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    plan = await session.get(Plan, int(callback.data.split(":")[-1]))
    if not plan or plan.owner_reseller_id != owner_id:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await state.update_data(description_plan_id=int(plan.id))
    await callback.answer()
    await ask_text(
        callback,
        state,
        prompt="توضیح پلن را بفرستید؛ به مشتری در لیست پلن‌ها نمایش داده می‌شود. برای حذف «🗑 پاک کردن» را بزنید:",
        cancel_code="rs_pln",
        fsm_state=ResellerPlanStates.edit_description,
        edit=True,
        quick=(CLEAR_ANSWER,),
    )


@router.message(ResellerPlanStates.edit_description)
async def res_plan_description_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile or not has_bot_perm(profile, "plans"):
        await state.clear()
        return
    if kb.is_cancel_text(message.text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(
            message, state, session, db_user,
            is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
        ):
            return
        await _cancel_to_plans(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        return
    data = await state.get_data()
    plan = await session.get(Plan, int(data.get("description_plan_id") or 0))
    if not plan or plan.owner_reseller_id != owner_id:
        await state.clear()
        await message.answer(feedback.NOT_FOUND)
        return
    text, premium = premium_text_from_message(message.text, message.entities, limit=PLAN_DESCRIPTION_LIMIT)
    if text == "-":
        text, premium = "", None
    plan.description, plan.description_rich = text or None, premium
    await session.commit()
    await state.clear()
    await message.answer(
        feedback.SAVED_CHECK + "\n\n" + await _plan_text_for(session, plan),
        reply_markup=_plan_item_kb(plan),
    )


@router.callback_query(F.data.regexp(r"^res:plan:hwid:\d+$"))
async def res_plan_hwid_ask(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.nav_input import ask_text

    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    plan = await session.get(Plan, int(callback.data.split(":")[-1]))
    if not plan or plan.owner_reseller_id != owner_id:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await state.update_data(hwid_plan_id=int(plan.id))
    await callback.answer()
    await ask_text(
        callback,
        state,
        prompt=BOT_DEVICE_PROMPT,
        cancel_code="rs_pln",
        fsm_state=ResellerPlanStates.edit_hwid,
        edit=True,
    )


@router.message(ResellerPlanStates.edit_hwid)
async def res_plan_hwid_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile or not has_bot_perm(profile, "plans"):
        await state.clear()
        return
    if kb.is_cancel_text(message.text):
        await _cancel_to_plans(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        return
    data = await state.get_data()
    plan = await session.get(Plan, int(data.get("hwid_plan_id") or 0))
    # Re-checked at the write: the plan must still belong to this shop.
    if not plan or plan.owner_reseller_id != owner_id:
        await state.clear()
        await message.answer(feedback.NOT_FOUND)
        return
    try:
        limit = device_limit_from_bot_text(message.text)
        await change_plan_device_limit(shop_quota_staff(profile), plan, limit, session=session)
    except ValueError as exc:
        await message.answer(html.escape(str(exc)))
        return
    await session.commit()
    await state.clear()
    await message.answer(
        feedback.SAVED_CHECK + "\n\n" + await _plan_text_for(session, plan),
        reply_markup=_plan_item_kb(plan),
    )


@router.callback_query(F.data.startswith("res:plan:tog:"))
async def res_plan_toggle(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    plan = await session.get(Plan, int(callback.data.split(":")[-1]))
    if not plan or plan.owner_reseller_id != owner_id or plan.is_trial:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    plan.is_active = not plan.is_active
    await session.commit()
    await callback.answer(feedback.SAVED)
    if callback.message:
        await safe_edit_text(
            callback.message,
            await _plan_text_for(session, plan),
            reply_markup=_plan_item_kb(plan),
        )


@router.callback_query(F.data.regexp(r"^res:plan:carry:[vt]:\d+$"))
async def res_plan_carry_toggle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    _, _, _, code, plan_id = callback.data.split(":")
    plan = await session.get(Plan, int(plan_id))
    if not plan or plan.owner_reseller_id != owner_id or plan.is_trial:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    toggle_plan_carry(plan, CARRY_CODES[code])
    await session.commit()
    await callback.answer(feedback.SAVED)
    if callback.message:
        await safe_edit_text(
            callback.message,
            await _plan_text_for(session, plan),
            reply_markup=_plan_item_kb(plan),
        )


@router.callback_query(F.data.startswith("res:plan:del:"))
async def res_plan_delete(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    from app.services.plans_catalog import PlanDeleteBlocked, delete_shop_plan

    plan = await session.get(Plan, int(callback.data.split(":")[-1]))
    if not plan or plan.owner_reseller_id != owner_id or plan.is_trial:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    try:
        await delete_shop_plan(session, plan)
        await session.commit()
    except PlanDeleteBlocked as e:
        try:
            await session.rollback()
        except Exception:
            logger.debug("res_plan_delete: ignored failure", exc_info=True)
        msg = e.message if len(e.message) <= 180 else e.message[:177] + "…"
        await callback.answer(msg, show_alert=True)
        return
    await callback.answer(feedback.DELETED)
    plans = await _list_plans(session, owner_id)
    if callback.message:
        await safe_edit_text(
            callback.message,
            "پلن حذف شد.\n💎 <b>پلن‌های فروش</b>",
            reply_markup=await _plans_kb(session, plans, reseller_id=owner_id),
        )


@router.callback_query(F.data == "res:plan:add")
async def res_plan_add(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=feedback.ENTER_PLAN_NAME,
        cancel_code="rs_pln",
        fsm_state=ResellerPlanStates.name,
        edit=True,
    )


@router.message(ResellerPlanStates.name)
async def res_plan_name(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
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
        await _cancel_to_plans(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        return
    await state.update_data(name=(message.text or "").strip(), owner_id=owner_id)
    from app.bot.nav_input import ask_text

    await ask_text(
        message,
        state,
        prompt=feedback.ENTER_PRICE_TOMAN,
        cancel_code="rs_pln",
        fsm_state=ResellerPlanStates.price,
        edit=False,
    )


@router.message(ResellerPlanStates.price)
async def res_plan_price(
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
        await _cancel_to_plans(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        return
    try:
        price = int((message.text or "").replace(",", "").replace("٬", ""))
    except ValueError:
        await message.answer(feedback.ENTER_ONE_VALID_NUMBER)
        return
    await state.update_data(price=price)
    from app.bot.nav_input import ask_text

    await ask_text(
        message,
        state,
        prompt="مدت اعتبار را به روز بفرستید؛ مثلاً 30.",
        cancel_code="rs_pln",
        fsm_state=ResellerPlanStates.days,
        edit=False,
    )


@router.message(ResellerPlanStates.days)
async def res_plan_days(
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
        await _cancel_to_plans(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        return
    try:
        days = max(1, int(message.text or "30"))
    except ValueError:
        await message.answer(feedback.ENTER_ONE_VALID_NUMBER)
        return
    await state.update_data(days=days)
    from app.bot.nav_input import ask_text

    await ask_text(
        message,
        state,
        prompt=feedback.ENTER_VOLUME_GB,
        cancel_code="rs_pln",
        fsm_state=ResellerPlanStates.gb,
        edit=False,
        quick=(UNLIMITED_ANSWER,),
    )


@router.message(ResellerPlanStates.gb)
async def res_plan_gb(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser,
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
        await _cancel_to_plans(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        return
    raw = (message.text or "").strip().replace(",", ".")
    try:
        gb_val = parse_bot_float(raw)
    except ValueError:
        await message.answer(feedback.ENTER_VALID_NUMBER_SHORT)
        return
    gb = None if gb_val <= 0 else gb_val
    await state.update_data(gb=gb)
    owner_id, profile = await _actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if not owner_id or not profile:
        await state.clear()
        await message.answer("این بخش فقط برای نماینده است.")
        return
    staff = await _staff_ctx(profile, session)
    from app.services.plan_categories import list_categories

    cats = await list_categories(session, staff, active_only=True)
    await state.update_data(owner_id=owner_id, _res_plan_staff_ready=1)
    await state.set_state(ResellerPlanStates.category)
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="بدون دسته", callback_data="res:plan:newcat:0")]
    ]
    for c in cats[:20]:
        rows.append(
            [
                InlineKeyboardButton(
                    text=c.name[:48],
                    callback_data=f"res:plan:newcat:{c.id}",
                    icon_custom_emoji_id=getattr(c, "icon_custom_emoji_id", None),
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="❌ انصراف", callback_data=PLANS_SCREEN)])
    await message.answer(
        "🏷 برچسب دسته را انتخاب کنید (اختیاری):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


async def _reseller_continue_pg_mode(
    message_or_cb: Message | CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    profile: ResellerProfile,
    owner_id: int,
) -> None:
    staff = await _staff_ctx(profile, session)
    templates, groups, pg_error = await load_pg_plan_options(staff, session=session)
    await state.update_data(templates=templates, groups=groups, owner_id=owner_id)
    rows: list[list[InlineKeyboardButton]] = []
    if groups and not role_requires_template(staff):
        rows.append(
            [InlineKeyboardButton(text="📦 انتخاب گروه پاسارگارد", callback_data="res:plan:mode:groups")]
        )
    panel_groups = panel_groups_offered(staff, visible_groups=groups, pg_error=pg_error)
    if panel_groups:
        rows.append(
            [InlineKeyboardButton(text=f"🗂 {PANEL_GROUPS_LABEL}", callback_data="res:plan:mode:panel")]
        )
    if templates:
        rows.append(
            [InlineKeyboardButton(text="🧩 انتخاب تمپلیت", callback_data="res:plan:mode:tpl")]
        )
    rows.append([InlineKeyboardButton(text="❌ انصراف", callback_data="res:plans")])
    await state.set_state(ResellerPlanStates.mode)
    note = f"\n⚠️ پاسارگارد: {pg_error}" if pg_error else ""
    target_msg = (
        message_or_cb
        if isinstance(message_or_cb, Message)
        else message_or_cb.message
    )
    if not groups and not templates and not panel_groups:
        await state.clear()
        if target_msg:
            await target_msg.answer(
                "گروه یا تمپلیت مجازی در نقش پاسارگارد شما نیست.\n"
                "از وب‌پنل → پاسارگارد دسترسی‌ها را بررسی کنید یا از ادمین بخواهید نقش را باز کند."
                + note,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(None, PLANS_SCREEN)]]),
            )
        return
    if target_msg:
        await target_msg.answer(
            "منبع ساخت سرویس در پاسارگارد را انتخاب کنید:" + note,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )


@router.message(ResellerPlanStates.category)
async def res_plan_category_cancel(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    if kb.is_cancel_text(message.text):
        await _cancel_to_plans(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        return
    await message.answer("دسته را از دکمه‌های زیر پیام انتخاب کنید، یا انصراف بزنید.")


@router.callback_query(F.data.startswith("res:plan:newcat:"), ResellerPlanStates.category)
async def res_plan_new_category(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import resolve_category_for_plan_write
    from app.services.redact import user_safe_error
    from app.services.shop_scope import ShopScopeError

    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    staff = await _staff_ctx(profile, session)
    raw = callback.data.rsplit(":", 1)[-1]
    try:
        if raw in {"0", ""}:
            cat_id = None
        else:
            cat_id = await resolve_category_for_plan_write(session, staff, raw)
    except (ShopScopeError, ValueError) as e:
        await callback.answer(user_safe_error(e, limit=160), show_alert=True)
        return
    await state.update_data(category_id=cat_id)
    await callback.answer()
    await _reseller_continue_pg_mode(callback, state, session, profile, owner_id)


@router.message(ResellerPlanStates.mode)
async def res_plan_mode_cancel(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    if kb.is_cancel_text(message.text):
        await _cancel_to_plans(
            message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        return
    await message.answer("منبع را از دکمه‌های زیر پیام انتخاب کنید، یا انصراف بزنید.")


@router.callback_query(F.data == "res:plan:mode:groups", ResellerPlanStates.mode)
async def res_plan_pick_groups(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser):
    data = await state.get_data()
    groups = data.get("groups") or []
    if not groups:
        await callback.answer(feedback.NO_GROUPS, show_alert=True)
        return
    await callback.answer()
    # Multi-select via toggling; start with empty then save
    await state.update_data(selected_groups=[])
    rows = []
    for g in groups[:30]:
        gid = int(g.get("id") or 0)
        name = g.get("name") or gid
        rows.append(
            [InlineKeyboardButton(text=f"▫️ {name}", callback_data=f"res:plan:g:{gid}")]
        )
    rows.append([InlineKeyboardButton(text="✅ ذخیره پلن", callback_data="res:plan:save:groups")])
    rows.append([InlineKeyboardButton(text="⬅️ انصراف", callback_data="res:plans")])
    if callback.message:
        await callback.message.edit_text(
            "گروه‌ها را انتخاب کنید (چندتایی)، بعد ذخیره:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )


@router.callback_query(F.data.startswith("res:plan:g:"), ResellerPlanStates.mode)
async def res_plan_toggle_group(callback: CallbackQuery, state: FSMContext):
    gid = int(callback.data.split(":")[-1])
    data = await state.get_data()
    selected = list(data.get("selected_groups") or [])
    if gid in selected:
        selected.remove(gid)
    else:
        selected.append(gid)
    await state.update_data(selected_groups=selected)
    groups = data.get("groups") or []
    rows = []
    for g in groups[:30]:
        id_ = int(g.get("id") or 0)
        name = g.get("name") or id_
        mark = "✅" if id_ in selected else "▫️"
        rows.append(
            [InlineKeyboardButton(text=f"{mark} {name}", callback_data=f"res:plan:g:{id_}")]
        )
    rows.append([InlineKeyboardButton(text="✅ ذخیره پلن", callback_data="res:plan:save:groups")])
    rows.append([InlineKeyboardButton(text="⬅️ انصراف", callback_data="res:plans")])
    await callback.answer()
    if callback.message:
        await callback.message.edit_reply_markup(
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )


@router.callback_query(F.data == "res:plan:save:groups", ResellerPlanStates.mode)
async def res_plan_save_groups(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    data = await state.get_data()
    selected = [int(x) for x in (data.get("selected_groups") or [])]
    await _save_group_plan(
        callback, state, session, db_user, selected,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )


@router.callback_query(F.data == "res:plan:mode:panel", ResellerPlanStates.mode)
async def res_plan_save_panel_groups(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    await _save_group_plan(
        callback, state, session, db_user, [],
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )


async def _save_group_plan(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    selected: list[int],
    *,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> None:
    """Save a group-mode plan; no selection means the panel assigns the groups, when the role allows it."""
    owner_id, profile = await _actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    staff = await _staff_ctx(profile, session)
    try:
        target = await resolve_plan_group_target(session, staff, selected)
    except ValueError as e:
        await callback.answer(str(e)[:190], show_alert=True)
        return
    data = await state.get_data()
    cat_raw = data.get("category_id")
    category_id = int(cat_raw) if cat_raw not in (None, "", 0, "0") else None
    plan = Plan(
        name=str(data.get("name") or "پلن").strip(),
        price=int(data.get("price") or 0),
        duration_days=int(data.get("days") or 30),
        data_limit_gb=data.get("gb"),
        owner_reseller_id=owner_id,
        category_id=category_id,
        is_active=True,
    )
    apply_plan_group_target(plan, target)
    session.add(plan)
    await session.commit()
    await state.clear()
    await callback.answer(feedback.SAVED)
    plans = await _list_plans(session, owner_id)
    if callback.message:
        await safe_edit_text(
            callback.message,
            f"✅ پلن «{html.escape(plan.name)}» ساخته شد.\n" + await _plan_text_for(session, plan),
            reply_markup=await _plans_kb(session, plans, reseller_id=owner_id),
        )


@router.callback_query(F.data == "res:plan:mode:tpl", ResellerPlanStates.mode)
async def res_plan_pick_tpl(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    templates = data.get("templates") or []
    if not templates:
        await callback.answer(feedback.NO_TEMPLATES, show_alert=True)
        return
    await callback.answer()
    rows = []
    for t in templates[:30]:
        tid = int(t.get("id") or 0)
        name = t.get("name") or tid
        rows.append(
            [InlineKeyboardButton(text=f"#{tid} {name}", callback_data=f"res:plan:t:{tid}")]
        )
    rows.append([InlineKeyboardButton(text="⬅️ انصراف", callback_data="res:plans")])
    if callback.message:
        await callback.message.edit_text(
            feedback.PICK_TEMPLATE,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )


@router.callback_query(F.data.startswith("res:plan:t:"), ResellerPlanStates.mode)
async def res_plan_save_tpl(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    owner_id, profile = await _actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    tid = int(callback.data.split(":")[-1])
    staff = await _staff_ctx(profile, session)
    template_denial = plan_template_denial(staff, tid)
    if template_denial:
        await callback.answer(template_denial, show_alert=True)
        return
    data = await state.get_data()
    cat_raw = data.get("category_id")
    category_id = int(cat_raw) if cat_raw not in (None, "", 0, "0") else None
    plan = Plan(
        name=str(data.get("name") or "پلن").strip(),
        price=int(data.get("price") or 0),
        duration_days=int(data.get("days") or 30),
        data_limit_gb=data.get("gb"),
        pg_template_id=tid,
        pg_group_ids=None,
        owner_reseller_id=owner_id,
        category_id=category_id,
        is_active=True,
    )
    session.add(plan)
    await session.commit()
    await state.clear()
    await callback.answer(feedback.SAVED)
    plans = await _list_plans(session, owner_id)
    if callback.message:
        await safe_edit_text(
            callback.message,
            f"✅ پلن «{html.escape(plan.name)}» ساخته شد.\n" + await _plan_text_for(session, plan),
            reply_markup=await _plans_kb(session, plans, reseller_id=owner_id),
        )


@router.callback_query(F.data.startswith("res:plan:catpick:"))
async def res_plan_cat_pick(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import list_categories

    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    plan = await session.get(Plan, int(callback.data.split(":")[-1]))
    if not plan or plan.owner_reseller_id != owner_id or plan.is_trial:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    staff = await _staff_ctx(profile, session)
    cats = await list_categories(session, staff, active_only=False)
    active = [c for c in cats if c.is_active]
    selected = int(plan.category_id) if plan.category_id else None
    if selected:
        for c in cats:
            if int(c.id) == selected and c not in active:
                active.append(c)
                break
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=("✅ " if not selected else "") + "بدون دسته",
                callback_data=f"res:plan:setcat:{plan.id}:0",
            )
        ]
    ]
    for c in active[:20]:
        mark = "✅ " if selected and int(c.id) == selected else ""
        suffix = "" if c.is_active else " (خاموش)"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{mark}{c.name}{suffix}"[:48],
                    callback_data=f"res:plan:setcat:{plan.id}:{c.id}",
                    icon_custom_emoji_id=getattr(c, "icon_custom_emoji_id", None),
                )
            ]
        )
    rows.append(
        [kb.back_button(None, f"res:plan:view:{plan.id}")]
    )
    await callback.answer()
    if callback.message:
        await safe_edit_text(
            callback.message,
            "🏷 برچسب دسته (اختیاری):",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )


@router.callback_query(F.data.startswith("res:plan:setcat:"))
async def res_plan_set_cat(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.services.plan_categories import resolve_category_for_plan_write
    from app.services.redact import user_safe_error
    from app.services.shop_scope import ShopScopeError

    owner_id, profile = await _actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile:
        await callback.answer(feedback.NOT_RESELLER, show_alert=True)
        return
    if not has_bot_perm(profile, "plans"):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    parts = callback.data.split(":")
    # res:plan:setcat:{pid}:{cid}
    if len(parts) < 5:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    plan = await session.get(Plan, int(parts[3]))
    if not plan or plan.owner_reseller_id != owner_id or plan.is_trial:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    staff = await _staff_ctx(profile, session)
    raw = parts[4]
    try:
        if raw in {"0", ""}:
            plan.category_id = None
        else:
            plan.category_id = await resolve_category_for_plan_write(
                session,
                staff,
                raw,
                allow_inactive_id=plan.category_id,
            )
        await session.commit()
    except (ShopScopeError, ValueError) as e:
        await callback.answer(user_safe_error(e, limit=160), show_alert=True)
        return
    await callback.answer(feedback.SAVED)
    if callback.message:
        await safe_edit_text(
            callback.message,
            await _plan_text_for(session, plan),
            reply_markup=_plan_item_kb(plan),
        )
