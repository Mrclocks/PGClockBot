"""Reply-keyboard navigation: main menu, submenus, back stack, restore."""

from __future__ import annotations

from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardMarkup, Message, ReplyKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.edit_mode import with_text_edit_row
from app.bot.service_name_step import show_service_name_step
from app.db.models import BotUser, Order, UserService
from app.services.bot_texts import INVOICE
from app.services.child_applications import MENU_BUY, MENU_OWN, child_menu
from app.services.shop_menu_order import CHILD_ITEM, CHILD_OWN_ACTION, child_is_hidden
from app.services.custom_service_name import needs_service_name
from app.services.shop_ended import may_open_subscription
from app.services.service_scope import shop_services_clause
from app.services.staff_free_checkout import may_take_order_free
from app.services.trial_offer import TRIAL_MENU_KEY, customer_trial_plans, shows_trial_on_keyboard
from app.services.users import current_shop_reseller_id, get_all_settings
import logging

logger = logging.getLogger(__name__)

# FSM data keys (do not collide with shop/wallet payload keys)
NAV_LEVEL = "_kb_nav"
NAV_STACK = "_kb_stack"
PAY_ORDER_ID = "_pay_order_id"
# Sticky while the ReplyKeyboard is the customer «as_user» preview (survives
# nested shop/wallet taps that change NAV_LEVEL away from NAV_USER_PREVIEW).
USER_PREVIEW_ACTIVE = "_user_preview_active"
# Within-section step (reply Back restores this before popping the keyboard level)
CHILD_ACTIONS = {MENU_BUY: CHILD_ITEM, MENU_OWN: CHILD_OWN_ACTION}

SHOP_STEP = "_shop_step"  # hub | plans | custom | wholesale
LOY_STEP = "_loy_step"  # hub | referral | points | rewards | wheel | history

NAV_MAIN = "main"
NAV_SHOP = "shop"
NAV_SERVICES = "services"
NAV_WALLET = "wallet"
NAV_SUPPORT = "support"
NAV_LOYALTY = "loyalty"
NAV_ADMIN_LOYALTY = "admin_loyalty"
NAV_ADMIN = "admin"
NAV_ADMIN_OPS = "admin_ops"
NAV_ADMIN_PEOPLE = "admin_people"
NAV_ADMIN_PRODUCT = "admin_product"
NAV_ADMIN_MARKETING = "admin_marketing"
NAV_ADMIN_GIFTS = "admin_gifts"
NAV_ADMIN_CAMPAIGNS = "admin_campaigns"
NAV_ADMIN_CASHBACK = "admin_cashback"
NAV_ADMIN_SYSTEM = "admin_system"
NAV_ADMIN_PG = "admin_pg"
NAV_ADMIN_USERS = "admin_users"
NAV_ADMIN_RESELLERS = "admin_resellers"
NAV_ADMIN_SETTINGS = "admin_settings"
NAV_ADMIN_BACKUP = "admin_backup"
NAV_ADMIN_BROADCAST = "admin_broadcast"
NAV_ADMIN_PLANS = "admin_plans"
NAV_ADMIN_PLANS_AUDIENCE = "admin_plans_audience"
NAV_ADMIN_PLANS_KIND = "admin_plans_kind"
NAV_ADMIN_PLANS_ADD_TYPE = "admin_plans_add_type"
NAV_ADMIN_REPORTS = "admin_reports"
# The hubs merged into the admin home; a back stack saved before the merge still leads there.
NAV_ADMIN_HOME_LEVELS = frozenset(
    {NAV_ADMIN, NAV_ADMIN_OPS, NAV_ADMIN_PEOPLE, NAV_ADMIN_PRODUCT, NAV_ADMIN_SYSTEM, NAV_ADMIN_PLANS_AUDIENCE}
)
NAV_RESELLER = "reseller"
NAV_RESELLER_SETTINGS = "reseller_settings"
NAV_RESELLER_PLANS = "reseller_plans"
NAV_RESELLER_APPLY = "reseller_apply"
NAV_PAY = "pay"
NAV_TOPUP_PAY = "topup_pay"
NAV_USER_PREVIEW = "user_preview"
NAV_SERVICE = "service"
NAV_REVIEW = "review"

# Home notes that add nothing to the welcome itself.
_PLAIN_HOME_NOTES = frozenset({"🏠 منوی اصلی", "منوی اصلی", "لغو شد.", "لغو شد", "انصراف."})

# FSM payload keys for selected entities
SERVICE_ID = "_svc_id"
REVIEW_KIND = "_rev_kind"  # order | payment | resapp
REVIEW_ID = "_rev_id"


async def user_has_services(session: AsyncSession, user_id: int) -> bool:
    result = await session.execute(
        select(UserService.id)
        .where(UserService.bot_user_id == user_id, shop_services_clause(current_shop_reseller_id()))
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


async def user_sees_my_services(
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> bool:
    """True when My Services should appear (VPN rows, reseller capacity, or the add-existing entry).

    While «افزودن سرویس قبلی» is on and its add button is placed in «سرویس‌های من», the button is
    shown to everybody, because a customer without services has no other way to reach it.
    """
    if await user_has_services(session, int(db_user.id)):
        return True
    from app.bot.service_import_ui import import_in_services

    if import_in_services(await get_all_settings(session)):
        return True
    from app.services.reseller_access import load_reseller_my_service_profile

    profile = await load_reseller_my_service_profile(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    return profile is not None


async def keyboard_shows_trial(session: AsyncSession, ui: dict, user_id: int) -> bool:
    """«دریافت تست» belongs on this customer's main keyboard.

    The cheap setting checks run first, so a shop that keeps the button in the home offer pays
    no query for it on every menu.
    """
    if not shows_trial_on_keyboard(ui) or TRIAL_MENU_KEY not in kb._menu_order(ui):
        return False
    return bool(await customer_trial_plans(session, ui, int(user_id)))


async def _platform_admin_menu_flags(
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
) -> tuple[frozenset[str], bool]:
    """Live PG menu keys + representative-create flag for platform admin keyboards."""
    from app.bot.auth import (
        bot_migrated_pg_features,
        is_bot_owner_principal,
        platform_can_manage_representatives,
    )

    feats: frozenset[str] = frozenset()
    can_reps = False
    try:
        if await is_bot_owner_principal(
            session, db_user, is_reseller_bot=is_reseller_bot
        ):
            feats = await bot_migrated_pg_features(
                session, db_user, is_reseller_bot=is_reseller_bot
            )
            can_reps = await platform_can_manage_representatives()
    except Exception:
        feats = frozenset()
        can_reps = False
    return feats, can_reps


async def _child_action(
    session: AsyncSession, db_user: BotUser, shop_id: int | None, ui: dict[str, str], *, is_preview: bool
) -> str | None:
    """The sub-representation button of a shop's customer menu; the preview shows what a customer would get."""
    if not shop_id:
        return None
    is_hidden = child_is_hidden(ui)
    return CHILD_ACTIONS.get(await child_menu(session, db_user, shop_id, is_preview=is_preview, is_hidden=is_hidden) or "")


async def build_main_reply_keyboard(
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
    as_user: bool = False,
    ui: dict | None = None,
) -> tuple[ReplyKeyboardMarkup, dict, str]:
    from app.services.reseller_access import (
        effective_menu_role,
        is_representative,
        is_shop_owner_on_main_bot,
        load_reseller_actor,
    )

    if ui is None:
        ui = await get_all_settings(session)
    role = await effective_menu_role(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    # Shop owner/staff on their dedicated bot → management hub (like platform admin)
    if role == "reseller" and is_reseller_bot and not as_user:
        _, profile = await load_reseller_actor(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        can_add = False
        if profile is not None:
            from app.services.representative_unification import (
                shop_bot_can_manage_representatives,
            )

            can_add = await shop_bot_can_manage_representatives(
                session,
                db_user,
                is_reseller_bot=True,
                reseller_owner_id=reseller_owner_id,
            )
        markup = kb.reseller_hub_main_keyboard(
            profile, ui, can_add_representative=can_add
        )
        return markup, ui, role
    # Staff who own services see «سرویس‌های من» too, so every path builds the same menu.
    has = await user_sees_my_services(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    show_creds = is_shop_owner_on_main_bot(db_user, is_reseller_bot=is_reseller_bot)
    owner_profile = None
    if show_creds and not as_user:
        from app.services.resellers import get_reseller_profile

        owner_profile = await get_reseller_profile(session, int(db_user.id))
        if owner_profile is not None and not await may_open_subscription(session, owner_profile):
            owner_profile = None
    pg_feats: frozenset[str] | set[str] | None = None
    can_reps = True
    if role == "admin" and not as_user:
        pg_feats, can_reps = await _platform_admin_menu_flags(
            session, db_user, is_reseller_bot=is_reseller_bot
        )
    from app.services.users import on as _setting_on

    # Apply CTA is for normal customers only. Admins/resellers already staff;
    # preview (as_user) still shows it so the customer menu looks accurate.
    show_apply = (
        not is_reseller_bot
        and _setting_on(ui.get("show_reseller_apply"))
        and "reseller_apply" in set(kb._menu_order(ui))
        and (as_user or (role == "user" and not await is_representative(session, db_user)))
    )
    # Like the home offer: a customer menu only, never the admin's own keyboard.
    show_trial = (as_user or role != "admin") and await keyboard_shows_trial(session, ui, int(db_user.id))
    shop_id = reseller_owner_id if is_reseller_bot else None
    markup = kb.main_reply_keyboard(
        role,
        has_services=has,
        ui=ui,
        as_user=as_user,
        show_reseller_creds=show_creds,
        show_reseller_apply=show_apply,
        profile=owner_profile,
        pg_features=pg_feats,
        can_manage_representatives=can_reps,
        show_trial=show_trial,
        child_action=await _child_action(session, db_user, shop_id, ui, is_preview=as_user),
    )
    return markup, ui, role


# Keys preserved across FSM clears so reply Back still has a stack.
NAV_PRESERVE_KEYS = frozenset(
    {
        NAV_LEVEL,
        NAV_STACK,
        PAY_ORDER_ID,
        SERVICE_ID,
        REVIEW_KIND,
        REVIEW_ID,
        SHOP_STEP,
        LOY_STEP,
        "_shop_custom",
        "_shop_wholesale",
        "_adm_plans_aud",
        "_adm_plans_kind",
        "_pay_order_id",
    }
)


async def get_nav_level(state: FSMContext | None) -> str:
    if state is None:
        return NAV_MAIN
    data = await state.get_data()
    return str(data.get(NAV_LEVEL) or NAV_MAIN)


async def is_user_preview_active(state: FSMContext | None) -> bool:
    """True while the lasting ReplyKeyboard is the customer preview chrome."""
    if state is None:
        return False
    data = await state.get_data()
    if data.get(USER_PREVIEW_ACTIVE):
        return True
    return str(data.get(NAV_LEVEL) or "") == NAV_USER_PREVIEW


async def set_user_preview_active(state: FSMContext | None, active: bool) -> None:
    if state is None:
        return
    await state.update_data(**{USER_PREVIEW_ACTIVE: bool(active)})


async def set_nav_level(state: FSMContext | None, level: str, *, push: bool = True) -> None:
    """Set current keyboard level; optionally push previous onto the back stack."""
    if state is None:
        return
    data = await state.get_data()
    current = str(data.get(NAV_LEVEL) or NAV_MAIN)
    stack = list(data.get(NAV_STACK) or [])
    if push and current and current != level:
        stack.append(current)
        stack = stack[-8:]
    payload: dict = {NAV_LEVEL: level, NAV_STACK: stack}
    # Entering a fresh top-level shop/loyalty hub resets within-section steps.
    if level == NAV_SHOP:
        payload[SHOP_STEP] = "hub"
    elif level == NAV_LOYALTY:
        payload[LOY_STEP] = "hub"
    await state.update_data(**payload)


async def clear_nav(state: FSMContext | None) -> None:
    if state is None:
        return
    await state.update_data(
        **{
            NAV_LEVEL: NAV_MAIN,
            NAV_STACK: [],
            PAY_ORDER_ID: None,
            SHOP_STEP: None,
            LOY_STEP: None,
            USER_PREVIEW_ACTIVE: False,
        }
    )


async def clear_fsm_keep_nav(state: FSMContext | None) -> None:
    """Drop FSM state / draft fields but keep reply-keyboard navigation stack."""
    if state is None:
        return
    data = await state.get_data()
    keep = {k: data[k] for k in NAV_PRESERVE_KEYS if k in data}
    try:
        await state.clear()
    except Exception:
        logger.debug("clear_fsm_keep_nav: ignored failure", exc_info=True)
    try:
        await state.set_state(None)
    except Exception:
        logger.debug("clear_fsm_keep_nav: ignored failure", exc_info=True)
    if keep:
        await state.update_data(**keep)


async def set_shop_step(state: FSMContext | None, step: str) -> None:
    if state is None:
        return
    await state.update_data(**{SHOP_STEP: step})


async def set_loy_step(state: FSMContext | None, step: str) -> None:
    if state is None:
        return
    await state.update_data(**{LOY_STEP: step})


async def pop_nav_level(state: FSMContext | None) -> str:
    """Pop back stack and return the level to restore (defaults to main)."""
    if state is None:
        return NAV_MAIN
    data = await state.get_data()
    stack = list(data.get(NAV_STACK) or [])
    level = stack.pop() if stack else NAV_MAIN
    payload: dict = {NAV_LEVEL: level, NAV_STACK: stack}
    if level != NAV_SHOP:
        payload[SHOP_STEP] = None
    if level != NAV_LOYALTY:
        payload[LOY_STEP] = None
    await state.update_data(**payload)
    return level


async def buyer_main_reply_keyboard(
    session: AsyncSession,
    db_user: BotUser,
    *,
    order=None,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> tuple[ReplyKeyboardMarkup, dict]:
    """The buyer's own main menu after checkout/delivery («سرویس‌های من» shows once a service is owned).

    It is the same menu «شروع مجدد» builds: a staff buyer keeps «پنل ادمین», so nothing changes
    or disappears on the next restart.
    """
    rid = reseller_owner_id
    shop_bot = is_reseller_bot
    if order is not None:
        ord_rid = getattr(order, "reseller_id", None)
        if ord_rid:
            rid = int(ord_rid)
            shop_bot = True
    markup, ui, _role = await build_main_reply_keyboard(
        session,
        db_user,
        is_reseller_bot=shop_bot,
        reseller_owner_id=rid,
    )
    return markup, ui


async def clear_checkout_nav(state: FSMContext | None) -> None:
    """Drop pay/topup FSM nav so reply buttons leave the payment menu."""
    if state is None:
        return
    try:
        await state.clear()
    except Exception:
        logger.debug("clear_checkout_nav: ignored failure", exc_info=True)
    try:
        await state.update_data(**{NAV_LEVEL: NAV_MAIN, NAV_STACK: []})
    except Exception:
        logger.debug("clear_checkout_nav: ignored failure", exc_info=True)


async def restore_main_reply(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    *,
    text: str = "🏠 منوی اصلی",
    state: FSMContext | None = None,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> dict:
    """Back to step zero: the same fresh home as «شروع مجدد», with ``text`` as its notice.

    A plain «منوی اصلی» or «لغو شد» adds nothing to the welcome, so it is left out.
    """
    # start imports this module; import here to break the cycle.
    from app.bot.handlers.start import render_home

    if state is not None:
        try:
            await state.clear()
        except Exception:
            logger.debug("restore_main_reply: ignored failure", exc_info=True)
        try:
            await state.update_data(**{NAV_LEVEL: NAV_MAIN, NAV_STACK: []})
        except Exception:
            logger.debug("restore_main_reply: ignored failure", exc_info=True)
    ui = await get_all_settings(session)
    notice = None if (text or "").strip() in _PLAIN_HOME_NOTES else text
    await render_home(
        message, session, db_user, notice=notice,
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id, ui=ui,
    )
    return ui


async def acknowledge_receipt(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    *,
    text: str,
    state: FSMContext | None,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
    order=None,
) -> None:
    """Confirm a receipt without re-sending the welcome/home screen.

    Leaves the main reply keyboard and keeps the confirmation as a payment record.
    """
    from app.services.chat_records import keep_sent

    await clear_checkout_nav(state)
    main_kb, _ = await buyer_main_reply_keyboard(
        session,
        db_user,
        order=order,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    with keep_sent():
        await message.answer(text, reply_markup=main_kb)


async def show_nav_keyboard(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    level: str,
    *,
    text: str,
    state: FSMContext | None = None,
    push: bool = True,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
    profile=None,
    order_id: int | None = None,
    as_user: bool = False,
    **send_kw,
) -> dict:
    """Show the lasting reply keyboard and update nav stack (Option B).

    Nested menus are inline panels; ReplyKeyboard stays thin main anchors.
    ``NAV_USER_PREVIEW`` swaps to the customer KB plus an exit button.
    """
    _ = profile  # classic reseller submenu chrome removed
    ui = await get_all_settings(session)
    if state is not None:
        await set_nav_level(state, level, push=push)
        if order_id is not None:
            await state.update_data(**{PAY_ORDER_ID: int(order_id)})
        if level == NAV_USER_PREVIEW:
            await set_user_preview_active(state, True)

    if level == NAV_USER_PREVIEW:
        # Customer keyboard only — never leak admin/reseller hub buttons
        from app.db.models import Role as _Role

        from app.bot.service_import_ui import import_in_services

        has = await user_has_services(session, db_user.id) or import_in_services(ui)
        exit_action = (
            kb.REPLY_ACTION_RESELLER if is_reseller_bot else kb.REPLY_ACTION_ADMIN
        )
        from app.services.users import on as _setting_on

        preview_apply = (
            not is_reseller_bot
            and _setting_on(ui.get("show_reseller_apply"))
            and "reseller_apply" in set(kb._menu_order(ui))
        )
        markup = kb.main_reply_keyboard(
            _Role.USER.value,
            has_services=has,
            ui=ui,
            as_user=True,
            show_reseller_apply=preview_apply,
            preview_exit_action=exit_action,
            show_trial=await keyboard_shows_trial(session, ui, int(db_user.id)),
            child_action=await _child_action(
                session, db_user, reseller_owner_id if is_reseller_bot else None, ui, is_preview=True
            ),
        )
    elif level == NAV_REVIEW:
        # Approve/reject still uses a dedicated reply keyboard (FSM entity selected)
        markup = kb.review_reply_keyboard(ui)
    else:
        markup, ui, _ = await build_main_reply_keyboard(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            as_user=as_user,
            ui=ui,
        )
    await message.answer(text, reply_markup=markup, **send_kw)
    return ui


ORDER_PAY_PROMPT = "روش پرداخت را انتخاب کنید:"


async def present_order_pay(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    order_id: int,
    *,
    state: FSMContext | None = None,
    text: str = ORDER_PAY_PROMPT,
    summary: str | None = None,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> None:
    """Show order summary + payment methods in one inline panel (Option B).

    Pass ``summary`` (HTML order id / plan / amount). The panel text is
    ``summary + prompt`` so a prior edit of the same message is never needed.
    """
    from app.bot.nav_inline import present_inline_only

    ui = await get_all_settings(session)
    if state is not None:
        await set_nav_level(state, NAV_PAY, push=True)
        await state.update_data(**{PAY_ORDER_ID: int(order_id)})

    prompt = (text or ORDER_PAY_PROMPT).strip() or ORDER_PAY_PROMPT
    if summary and summary.strip():
        body = f"{summary.strip()}\n\n{prompt}"
    else:
        body = prompt
    order = await session.get(Order, int(order_id))
    if await needs_service_name(session, order):
        await show_service_name_step(message, state, int(order_id), summary=summary, ui=ui)
        return
    staff_free = await may_take_order_free(
        session,
        db_user,
        order,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    await present_inline_only(
        message,
        text=body,
        inline=_with_invoice_edit_row(kb.pay_methods(int(order_id), ui, staff_free=staff_free), summary),
    )


def _with_invoice_edit_row(markup: InlineKeyboardMarkup, summary: str | None) -> InlineKeyboardMarkup:
    """While edit mode is on, the payment screen offers its invoice texts for editing."""
    return with_text_edit_row(markup, INVOICE.id) if summary and summary.strip() else markup
