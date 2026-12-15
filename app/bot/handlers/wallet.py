from __future__ import annotations

import logging
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import bbc_checkout_view as bbc_view
from app.bot import keyboards as kb
from app.bot.chat_cleanup import keep_message
from app.bot.handlers.customer_orders import with_orders_button
from app.bot.handlers.psp_check import PICK_GATEWAY_TEXT, checkout_message, psp_gateway_picker
from app.bot.tg_utils import safe_edit_text
from app.config import get_settings
from app.db.models import BotUser, Order, Payment, PaymentMethod, PaymentStatus
from app.services.bbc_settlement import (
    CUSTOMER_UNAVAILABLE, BbcNotReady, ensure_gateway_ready, reusable_bbc_topup, start_bbc_checkout,
)
from app.services.payment_receipts import EXTRA_RECEIPT_WINDOW
from app.services.redact import user_safe_error
from app.services.formatting import format_message, format_toman, kv_line
from app.services.orders import MIN_TOPUP_AMOUNT, create_wallet_topup
from app.services.purchase_contact import WalletTopupContactRequired
from app.services.payment_limits import PaymentLimitError
from app.services.psp_gateways import gateway_choices
from app.bot.nav_input import retire_prompt_buttons
from app.services.receipts import submit_receipt
from app.services.action_center import payment_shop_clause
from app.services.users import current_shop_reseller_id, get_all_settings, on
from app.services.wallet import list_activity
from app.services.rich_screens import WALLET_HISTORY, shows_rich
from app.services.wallet_activity_view import ACTIVITY_LIMIT, activity_rich, activity_text
from app.services.wallet_topup import TOPUP_METHODS, TopupError, parse_typed_topup_amount
from app.services.crypto_rates import CryptoQuote, display_amount, quote_for_wallet, record_crypto_payment, validity_note
from app.services.bot_text_render import label_row
from app.services.message_variables import DOMAIN_PAYMENT, render_message_template
from app.services.rich_text import append_rich_setting, outbound_setting_text, rich_plain_text, rich_setting_html
from app.services import bot_feedback_texts as feedback
from app.services.screen_titles import screen_caption, screen_title_html

logger = logging.getLogger(__name__)

router = Router(name="wallet")


class WalletStates(StatesGroup):
    topup_amount = State()
    choose_method = State()
    waiting_receipt = State()
    gift_code = State()


async def build_wallet_home_text(
    session: AsyncSession,
    db_user: BotUser,
    ui: dict,
) -> str:
    """Customer wallet hub HTML: balance, and this shop's points while loyalty is on.

    Loyalty on/off must come from the same ``ui`` dict used for ``wallet_hub_keyboard``
    (shop-scoped ``get_all_settings``), not a second settings read.
    """
    from app.services.formatting import format_number, format_toman
    from app.services.loyalty import points_balance
    from app.services.users import current_shop_reseller_id, on
    from app.services.wallet import wallet_balance_for_context

    shop_id = current_shop_reseller_id()
    bal = await wallet_balance_for_context(session, db_user)
    lines = [label_row(ui, "wallet_label_balance", f"<b>{format_toman(bal, get_settings().currency)}</b>")]
    if on(ui.get("loyalty_enabled")):
        pts = await points_balance(session, db_user, shop_id)
        lines.append(label_row(ui, "wallet_label_points", f"<b>{format_number(pts)}</b>"))
    lines.extend(["", screen_caption(ui, "c.wallet")])
    return format_message(screen_title_html(ui, "c.wallet"), "\n".join(lines))


async def load_wallet_home(
    session: AsyncSession, db_user: BotUser
) -> tuple[str, InlineKeyboardMarkup]:
    """Shop-scoped wallet hub text + keyboard from one settings load."""
    from app.bot.nav_inline import wallet_hub_keyboard
    from app.services.users import current_shop_reseller_id, get_all_settings

    ui = await get_all_settings(session, reseller_id=current_shop_reseller_id())
    text = await build_wallet_home_text(session, db_user, ui)
    return text, wallet_hub_keyboard(ui)


async def prompt_gift_code(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    *,
    intro: str | None = None,
) -> None:
    from app.bot.nav_input import ask_text

    _ = session
    await ask_text(
        message,
        state,
        prompt=format_message(
            "🎁 کد هدیه",
            intro
            or "کد شارژ/هدیه را وارد کنید:\n(یا دستور <code>/gift کد</code>)",
        ),
        cancel_code="w_gift",
        fsm_state=WalletStates.gift_code,
        edit=False,
    )

async def redeem_gift_for_user(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    code: str,
    *,
    state: FSMContext | None = None,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> bool:
    """Redeem a charge code; returns True on success."""
    from app.services.charge_codes import redeem_charge_code

    try:
        row, balance = await redeem_charge_code(session, user=db_user, code=code)
        await session.commit()
    except ValueError as e:
        await message.answer(format_message("⚠️ کد هدیه", user_safe_error(e)))
        return False
    except Exception as e:
        await message.answer(format_message("❌ خطا", user_safe_error(e)))
        return False
    if state is not None:
        await state.clear()
    from app.bot.menu_nav import restore_main_reply

    await restore_main_reply(
        message,
        session,
        db_user,
        text=format_message(
            "✅ شارژ شد",
            f"کد <code>{row.code}</code> اعمال شد.\n"
            f"مبلغ: <b>{format_toman(row.amount, get_settings().currency)}</b>\n"
            f"موجودی جدید: <b>{format_toman(balance, get_settings().currency)}</b>",
        ),
        state=state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    return True

@router.message(Command("gift"))
async def cmd_gift(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    code = (command.args or "").strip()
    if code:
        await redeem_gift_for_user(
            message,
            session,
            db_user,
            code,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    await prompt_gift_code(message, state, session)

@router.message(WalletStates.gift_code)
async def wallet_gift_code(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.menu_nav import restore_main_reply
    from app.bot.nav_input import try_legacy_cancel

    ui = await get_all_settings(session)
    if kb.is_cancel_text(message.text) or kb.is_home_text(message.text, ui):
        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await restore_main_reply(
            message,
            session,
            db_user,
            text=feedback.CANCELLED,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    code = (message.text or "").strip()
    if not code:
        await message.answer("کد را وارد کنید یا انصراف بزنید.")
        return
    await redeem_gift_for_user(
        message,
        session,
        db_user,
        code,
        state=state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )

@router.callback_query(F.data == "wallet:home")
async def wallet_home(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    await callback.answer()
    text, markup = await load_wallet_home(session, db_user)
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)

@router.callback_query(F.data == "wallet:tx")
async def wallet_tx(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    await callback.answer()
    ui = await get_all_settings(session)
    txs = await list_activity(session, db_user.id, limit=ACTIVITY_LIMIT)
    currency = get_settings().currency
    if callback.message:
        from app.bot.nav_inline import wallet_hub_keyboard

        await safe_edit_text(
            callback.message,
            activity_text(txs, currency=currency),
            reply_markup=with_orders_button(wallet_hub_keyboard(ui)),
            rich_message=activity_rich(txs, currency=currency) if shows_rich(ui, WALLET_HISTORY) else None,
        )

@router.callback_query(F.data == "wallet:topup")
async def wallet_topup(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser):
    from app.bot.handlers.purchase_contact import prompt_wallet_topup_contact_if_needed

    ui = await get_all_settings(session)
    can_topup = any(
        on(ui.get(k))
        for k in (
            "pay_card_enabled",
            "pay_gateway_enabled",
            "pay_psp_enabled",
            "pay_bbc_enabled",
            "pay_crypto_enabled",
        )
    )
    if not can_topup:
        await callback.answer("روش شارژ فعالی تنظیم نشده", show_alert=True)
        return
    await callback.answer()
    if not callback.message:
        return
    from app.bot.nav_inline import present_inline_only, wallet_topup_presets_keyboard

    if await prompt_wallet_topup_contact_if_needed(callback.message, session, db_user, state, ui):
        return
    await state.set_state(WalletStates.topup_amount)
    await present_inline_only(
        callback.message,
        text=format_message(
            "➕ شارژ کیف پول",
            feedback.PICK_AMOUNT,
        ),
        inline=wallet_topup_presets_keyboard(ui),
    )
    return

async def present_topup_methods(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    amount: int,
    *,
    is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> None:
    """After amount is known — show pay methods on the inline panel."""
    ui = await get_all_settings(session)
    await state.set_state(WalletStates.choose_method)
    await state.update_data(topup_amount=amount)
    from app.bot import menu_nav as nav
    from app.bot.nav_inline import present_inline_only, topup_methods_keyboard

    body = format_message(
        "➕ شارژ کیف پول",
        f"{kv_line('💰', 'مبلغ', f'<b>{format_toman(amount, get_settings().currency)}</b>')}\n\n"
        + "روش واریز را انتخاب کنید:",
    )
    await nav.set_nav_level(state, nav.NAV_TOPUP_PAY, push=True)
    await present_inline_only(
        message, text=body, inline=topup_methods_keyboard(ui)
    )
    return

@router.message(WalletStates.topup_amount)
async def wallet_topup_amount(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None):
    from app.bot.menu_nav import restore_main_reply
    from app.bot.nav_input import try_legacy_cancel

    ui = await get_all_settings(session)
    if kb.is_cancel_text(message.text) or kb.is_home_text(message.text, ui):
        if kb.is_cancel_text(message.text) and await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await restore_main_reply(
            message,
            session,
            db_user,
            text=feedback.CANCELLED,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    try:
        amount = parse_typed_topup_amount(message.text)
    except TopupError as exc:
        from app.bot.nav_input import ask_text

        await ask_text(
            message,
            state,
            prompt=format_message("⚠️ خطا", str(exc)),
            cancel_code="w_amt",
            fsm_state=WalletStates.topup_amount,
        )
        return
    await _show_methods_for_typed_amount(message, state, ui, amount, push=True)


async def _show_methods_for_typed_amount(
    message: Message, state: FSMContext, ui: dict, amount: int, *, push: bool, note: str = ""
) -> None:
    """Turn the typed step into the pay-method panel for ``amount``; ``note`` heads the body."""
    from app.bot import menu_nav as nav
    from app.bot.nav_inline import topup_methods_keyboard
    from app.bot.nav_input import finish_text_step

    body = format_message(
        "➕ شارژ کیف پول",
        (f"{note}\n\n" if note else "")
        + f"{kv_line('💰', 'مبلغ', f'<b>{format_toman(amount, get_settings().currency)}</b>')}\n\n"
        + "روش واریز را انتخاب کنید:",
    )
    await state.set_state(WalletStates.choose_method)
    await state.update_data(topup_amount=amount)
    if push:
        await nav.set_nav_level(state, nav.NAV_TOPUP_PAY, push=True)
    await finish_text_step(message, state, text=body, inline=topup_methods_keyboard(ui))


async def _topup_instructions(
    session: AsyncSession,
    payment: Payment,
    method: str,
    ui: dict | None = None,
    *,
    card: dict | None = None,
    gateway: dict | None = None,
    wallet: dict | None = None,
    quote: CryptoQuote | None = None,
) -> tuple[str, InlineKeyboardMarkup, dict]:
    from app.services.payment_destinations import (
        enabled_cards,
        enabled_crypto_wallets,
        enabled_gateways,
    )
    if ui is None:
        ui = await get_all_settings(session)
    amount = format_toman(payment.amount, get_settings().currency)
    if quote is not None:
        amount = display_amount(quote, amount)
    rows: list[list[InlineKeyboardButton]] = []
    shop_title = rich_plain_text(ui.get("shop_title")) or ""
    append = f"\n\nسپس عکس رسید را بفرستید.\n(پرداخت #{payment.id})" + (
        validity_note(quote) if quote is not None else ""
    )
    raw = ""
    title = ""
    fallback = ""
    kwargs: dict = {
        "amount": amount,
        "shop_title": shop_title,
        "payment_id": payment.id,
    }
    if method == PaymentMethod.CARD.value:
        card = card or (enabled_cards(ui)[0] if enabled_cards(ui) else None)
        card_num = (card or {}).get("number") or ui.get("card_number") or "—"
        holder = (card or {}).get("holder") or ui.get("card_holder") or "—"
        raw = ui.get("card_pay_text") or ""
        title = "💳 کارت به کارت"
        kwargs.update(card=card_num, holder=holder)
        fallback = (
            f"مبلغ {amount} را کارت به کارت کنید:\n"
            f"<code>{card_num}</code>\n{holder}"
        )
    elif method == PaymentMethod.GATEWAY.value:
        gateway = gateway or (enabled_gateways(ui)[0] if enabled_gateways(ui) else None)
        name = (gateway or {}).get("name") or ui.get("gateway_name") or "درگاه"
        link = ((gateway or {}).get("link") or ui.get("gateway_link") or "").strip()
        if link:
            try:
                link = render_message_template(
                    link,
                    domain=DOMAIN_PAYMENT,
                    amount=payment.amount,
                    order_id=0,
                    payment_id=payment.id,
                    html=False,
                )
            except Exception:
                logger.debug("_topup_instructions: ignored failure", exc_info=True)
        raw = ui.get("gateway_pay_text") or ""
        title = f"🌐 {name}"
        kwargs.update(order_id=0, gateway_name=name)
        fallback = f"مبلغ {amount} را از طریق {name} پرداخت کنید."
        if link.startswith("http://") or link.startswith("https://"):
            rows.append([InlineKeyboardButton(text=f"ورود به {name}", url=link)])
    else:
        wallet = wallet or (enabled_crypto_wallets(ui)[0] if enabled_crypto_wallets(ui) else None)
        address = ((wallet or {}).get("address") or ui.get("crypto_address") or "").strip() or "—"
        asset = (wallet or {}).get("asset") or ui.get("crypto_asset") or "USDT"
        network = (wallet or {}).get("network") or ui.get("crypto_network") or "—"
        raw = ui.get("crypto_pay_text") or ""
        title = "💎 رمزارز"
        kwargs.update(asset=asset, network=network, address=address)
        fallback = f"{asset}: <code>{address}</code>\nمبلغ تقریبی {amount}"
    try:
        text, send_kw = outbound_setting_text(
            raw,
            title=title,
            domain=DOMAIN_PAYMENT,
            append=append,
            **kwargs,
        )
    except Exception:
        text = format_message(title, fallback + append)
        send_kw = {}
    rows.append([kb.back_button(ui, "wallet:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows), send_kw

async def _show_psp_topup(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: BotUser,
    ui: dict,
    *,
    amount: int,
    method: str,
    gateway_id: str | None,
) -> None:
    """Wallet top-up through an API gateway; asks which one first when the shop has several."""
    from app.services.payment_settlement import create_psp_checkout_with_details

    choices = gateway_choices(ui)
    if choices and gateway_id is None:
        await callback.answer()
        if callback.message:
            markup = psp_gateway_picker(
                choices, prefix="wtop", order_id=0, extra_rows=[[kb.back_button(ui, "wallet:home")]]
            )
            await safe_edit_text(callback.message, format_message("🏦 درگاه آنلاین", PICK_GATEWAY_TEXT), reply_markup=markup)
        return
    # Answer before the gateway call so Telegram does not expire the tap.
    await callback.answer("در حال آماده‌سازی درگاه…")
    try:
        payment = await create_wallet_topup(session, db_user.id, amount, method=method)
        settlement, card = await create_psp_checkout_with_details(
            session, payment, description=f"شارژ کیف پول #{payment.id}", gateway_id=gateway_id
        )
    except ValueError as e:
        if callback.message:
            await callback.message.answer(user_safe_error(e))
        return
    amount_txt = format_toman(amount, get_settings().currency)
    try:
        body = render_message_template(
            rich_setting_html(ui.get("psp_pay_text")),
            domain=DOMAIN_PAYMENT,
            amount=amount_txt,
            order_id=0,
            payment_id=payment.id,
            shop_title=rich_plain_text(ui.get("shop_title")),
        )
    except Exception:
        body = f"مبلغ {amount_txt} را از درگاه آنلاین پرداخت کنید."
    body += f"\n\n(پرداخت #{payment.id})"
    body, rows = checkout_message(callback, db_user, settlement, ui, body, card)
    rows.append(
        [kb.back_button(ui, "wallet:home")]
    )
    await state.clear()
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("🏦 درگاه آنلاین", body),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )


async def _show_bbc_topup(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: BotUser,
    ui: dict,
    *,
    amount: int,
    method: str,
) -> None:
    """Wallet top-up through «بزن به کارت»; an unused top-up of the same amount is reused."""
    try:
        await ensure_gateway_ready(session, current_shop_reseller_id())
    except BbcNotReady as exc:
        logger.warning("bezanbecard top-up refused: %s", exc)
        await callback.answer(CUSTOMER_UNAVAILABLE, show_alert=True)
        return
    try:
        payment = await reusable_bbc_topup(
            session, int(db_user.id), amount, shop_id=current_shop_reseller_id()
        ) or await create_wallet_topup(session, db_user.id, amount, method=method)
        checkout = await start_bbc_checkout(session, payment, description=f"شارژ کیف پول #{payment.id}")
    except BbcNotReady as exc:
        logger.warning("bezanbecard top-up refused: %s", exc)
        await callback.answer(CUSTOMER_UNAVAILABLE, show_alert=True)
        return
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()
    await state.clear()
    if callback.message is None:
        return
    rows = [*bbc_view.checkout_rows(checkout), [kb.back_button(ui, "wallet:home")]]
    text = bbc_view.checkout_text(
        ui,
        checkout,
        amount_toman=amount,
        currency=get_settings().currency,
        order_id=0,
        payment_id=int(payment.id),
    )
    await safe_edit_text(callback.message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    # The link and the exact amount must stay while the person pays elsewhere.
    keep_message(callback.message)


async def _verified_topup_amount(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, db_user: BotUser, ui: dict,
) -> int | None:
    from app.bot.handlers.purchase_contact import prompt_wallet_method_contact_if_needed

    data = await state.get_data()
    amount = int(data.get("topup_amount") or 0)
    if amount < MIN_TOPUP_AMOUNT:
        await callback.answer("ابتدا مبلغ شارژ را وارد کنید", show_alert=True)
        return None
    if await prompt_wallet_method_contact_if_needed(callback, session, db_user, state, ui):
        return None
    return amount


@router.callback_query(
    # Picker buttons are wtop:card:0:<dest_id> (order_id placeholder 0), matching shop pay:* shape.
    F.data.regexp(r"^wtop:(card|gateway|psp|crypto)(?::\d+(?::\w+)?)?$"),
    WalletStates.choose_method,
)
async def wtop_choose_method(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, db_user: BotUser
):
    from app.services.payment_destinations import (
        card_by_id,
        crypto_by_id,
        enabled_cards,
        enabled_crypto_wallets,
        enabled_gateways,
        gateway_by_id,
        inline_picker_markup,
        pick_card,
        random_card_enabled,
    )

    ui = await get_all_settings(session)
    parts = (callback.data or "").split(":")
    key = parts[1]
    # wtop:KEY | wtop:KEY:ORDER_ID | wtop:KEY:ORDER_ID:DEST_ID
    dest_id = parts[3] if len(parts) > 3 else None
    flag, method = TOPUP_METHODS[key]
    if not on(ui.get(flag)):
        await callback.answer("غیرفعال است", show_alert=True)
        return
    amount = await _verified_topup_amount(callback, session, state, db_user, ui)
    if amount is None:
        return

    if key == "psp":
        await _show_psp_topup(
            callback, session, state, db_user, ui, amount=amount, method=method, gateway_id=dest_id
        )
        return

    if key == "bbc":
        await _show_bbc_topup(callback, session, state, db_user, ui, amount=amount, method=method)
        return

    card = gateway = wallet = None
    if key == "card":
        items = enabled_cards(ui)
        if not items:
            await callback.answer("کارت تنظیم نشده", show_alert=True)
            return
        if len(items) > 1 and not dest_id and not random_card_enabled(ui):
            await callback.answer()
            markup = inline_picker_markup("card", items, order_id=0, prefix="wtop", ui=ui)
            markup = kb.with_back_row(markup, kb.TOPUP_PICKER_BACK, ui) if markup else None
            if callback.message and markup:
                await safe_edit_text(
                    callback.message,
                    format_message("💳 کارت", feedback.PICK_CARD),
                    reply_markup=markup,
                )
            return
        if dest_id:
            card = card_by_id(ui, dest_id)
        else:
            card = pick_card(items, f"topup:{db_user.id}:{amount}") if len(items) > 1 else items[0]
        if not card:
            await callback.answer("این کارت دیگر فعال نیست", show_alert=True)
            return
    elif key == "gateway":
        items = enabled_gateways(ui)
        if not items:
            await callback.answer("درگاه تنظیم نشده", show_alert=True)
            return
        if len(items) > 1 and not dest_id:
            await callback.answer()
            markup = inline_picker_markup("gateway", items, order_id=0, prefix="wtop", ui=ui)
            markup = kb.with_back_row(markup, kb.TOPUP_PICKER_BACK, ui) if markup else None
            if callback.message and markup:
                await safe_edit_text(
                    callback.message,
                    format_message("🌐 درگاه", feedback.PICK_GATEWAY),
                    reply_markup=markup,
                )
            return
        gateway = gateway_by_id(ui, dest_id) if dest_id else items[0]
        if not gateway:
            await callback.answer("این درگاه دیگر فعال نیست", show_alert=True)
            return
    else:
        items = enabled_crypto_wallets(ui)
        if not items:
            await callback.answer("ولت تنظیم نشده", show_alert=True)
            return
        if len(items) > 1 and not dest_id:
            await callback.answer()
            markup = inline_picker_markup("crypto", items, order_id=0, prefix="wtop", ui=ui)
            markup = kb.with_back_row(markup, kb.TOPUP_PICKER_BACK, ui) if markup else None
            if callback.message and markup:
                await safe_edit_text(
                    callback.message,
                    format_message("💎 رمزارز", "یکی از آدرس‌ها را انتخاب کنید:"),
                    reply_markup=markup,
                )
            return
        wallet = crypto_by_id(ui, dest_id) if dest_id else items[0]
        if not wallet:
            await callback.answer("این کیف پول ارز دیجیتال دیگر فعال نیست", show_alert=True)
            return

    quote = None
    if key == "crypto":
        try:
            quote = quote_for_wallet(ui, scope=current_shop_reseller_id(), wallet=wallet, toman=int(amount))
        except ValueError as e:
            await callback.answer(user_safe_error(e), show_alert=True)
            return
    try:
        payment = await create_wallet_topup(session, db_user.id, amount, method=method)
    except (PaymentLimitError, WalletTopupContactRequired) as e:
        await callback.answer(user_safe_error(e), show_alert=True)
        return
    if key == "crypto":
        await record_crypto_payment(session, payment.id, wallet=wallet, quote=quote)
    if key == "card" and on(ui.get("pay_card_auto_enabled")):
        try:
            from app.services.payment_settlement import create_card_auto_awaiting

            await create_card_auto_awaiting(session, payment)
        except ValueError as e:
            await callback.answer(user_safe_error(e), show_alert=True)
            return
    await callback.answer()
    text, markup, send_kw = await _topup_instructions(
        session, payment, method, ui=ui, card=card, gateway=gateway, wallet=wallet, quote=quote
    )
    if key == "card" and on(ui.get("pay_card_auto_enabled")):
        text, send_kw = append_rich_setting(text, send_kw, ui.get("card_auto_hint_text"))
    await state.set_state(WalletStates.waiting_receipt)
    await state.update_data(payment_id=payment.id, topup_amount=None)
    if callback.message:
        from app.bot.nav_input import remember_prompt, with_cancel_row

        hint = "\n\nعکس رسید را بفرستید یا انصراف بزنید:"
        await safe_edit_text(
            callback.message,
            text + hint,
            reply_markup=with_cancel_row(markup, "w_rcpt"),
            **send_kw,
        )
        await remember_prompt(state, callback.message, cancel_code="w_rcpt")
        # The card number or address must stay while the person pays elsewhere.
        keep_message(callback.message)

@router.message(WalletStates.choose_method)
async def wallet_choose_method_cancel(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.menu_nav import restore_main_reply
    from app.bot.nav_input import try_legacy_cancel

    ui = await get_all_settings(session)
    if kb.is_cancel_text(message.text) or kb.is_home_text(message.text, ui):
        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await restore_main_reply(
            message,
            session,
            db_user,
            text=feedback.CANCELLED,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    # The method panel leaves the chat when the bot answers, so every reply redraws it.
    try:
        amount = parse_typed_topup_amount(message.text)
    except TopupError:
        amount = int((await state.get_data()).get("topup_amount") or 0)
        note = "روش واریز را از دکمه‌های زیر انتخاب کنید؛ برای مبلغ دیگر، همان مبلغ را بفرستید."
    else:
        note = ""
    if amount < MIN_TOPUP_AMOUNT:
        # reply_nav imports this module; a top-level import would be circular.
        from app.bot.handlers.reply_nav import open_wallet_topup

        await open_wallet_topup(message, session, state, db_user=db_user)
        return
    await _show_methods_for_typed_amount(message, state, ui, amount, push=False, note=note)

@router.message(WalletStates.waiting_receipt, F.photo)
async def wallet_receipt_photo(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.menu_nav import restore_main_reply

    data = await state.get_data()
    payment = await session.get(Payment, data.get("payment_id"))
    if not payment or payment.user_id != db_user.id:
        await restore_main_reply(
            message,
            session,
            db_user,
            text=format_message("خطا", "پرداخت پیدا نشد."),
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    photo = message.photo[-1]
    keep_message(message)  # the buyer's receipt stays with the payment it belongs to
    await retire_prompt_buttons(message, state)
    await state.clear()
    text = await submit_receipt(
        session,
        payment,
        bot=message.bot,
        file_id=photo.file_id,
        file_unique_id=getattr(photo, "file_unique_id", None),
        user_tg_id=message.from_user.id if message.from_user else None,
    )
    # Receipt ack only — do not re-send welcome (restore_main_reply would glue the notice under it).
    from app.bot.menu_nav import acknowledge_receipt, clear_checkout_nav

    if text:
        await acknowledge_receipt(
            message,
            session,
            db_user,
            text=text,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            order=await session.get(Order, payment.order_id) if payment.order_id else None,
        )
    else:
        await clear_checkout_nav(state)

@router.message(WalletStates.waiting_receipt)
async def wallet_receipt_cancel(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.menu_nav import restore_main_reply
    from app.bot.nav_input import try_legacy_cancel

    ui = await get_all_settings(session)
    if kb.is_cancel_text(message.text) or kb.is_home_text(message.text, ui):
        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await restore_main_reply(
            message,
            session,
            db_user,
            text=feedback.CANCELLED,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    await message.answer("عکس رسید را بفرستید یا انصراف بزنید.")

# Only outside any input step: a photo sent while a flow waits for one (a group message, for example) is that flow's.
@router.message(F.photo, StateFilter(None))
async def generic_receipt(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Attach photo to latest awaiting payment for this user.

    A payment still waiting for its receipt comes first; otherwise a photo sent soon after the receipt
    of a pending payment joins that payment (a second page, an album) instead of being ignored.
    """
    from app.bot.menu_nav import restore_main_reply

    extra_since = datetime.now(timezone.utc) - EXTRA_RECEIPT_WINDOW
    result = await session.execute(
        select(Payment)
        .outerjoin(Order, Order.id == Payment.order_id)
        .where(
            Payment.user_id == db_user.id,
            Payment.status == PaymentStatus.PENDING.value,
            or_(Payment.receipt_file_id.is_(None), Payment.receipt_at >= extra_since),
            # Only a payment of the shop whose bot received the photo.
            payment_shop_clause(current_shop_reseller_id()),
        )
        .order_by(Payment.receipt_file_id.is_not(None), Payment.id.desc())
        .limit(1)
    )
    payment = result.scalar_one_or_none()
    if not payment:
        return
    photo = message.photo[-1]
    keep_message(message)  # the buyer's receipt stays with the payment it belongs to
    await retire_prompt_buttons(message, state)
    text = await submit_receipt(
        session,
        payment,
        bot=message.bot,
        file_id=photo.file_id,
        file_unique_id=getattr(photo, "file_unique_id", None),
        user_tg_id=message.from_user.id if message.from_user else None,
    )
    from app.bot.menu_nav import acknowledge_receipt, clear_checkout_nav

    if text:
        await acknowledge_receipt(
            message,
            session,
            db_user,
            text=text,
            state=state,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            order=await session.get(Order, payment.order_id) if payment.order_id else None,
        )
    else:
        await clear_checkout_nav(state)


def _register_wallet_cancel_codes() -> None:
    from app.bot.nav_input import CancelEntry, register_cancel_code

    async def _reopen_topup(message, session, db_user, state, **_kw):
        from app.bot.handlers.reply_nav import open_wallet_topup

        await open_wallet_topup(message, session, state, db_user=db_user)

    async def _reopen_wallet_home(message, session, db_user, state, **_kw):
        from app.bot.handlers.reply_nav import open_wallet_home

        await open_wallet_home(message, session, db_user, state, push=False)

    register_cancel_code("w_amt", CancelEntry(reopen=_reopen_topup))
    register_cancel_code("w_rcpt", CancelEntry(reopen=_reopen_topup))
    register_cancel_code("w_gift", CancelEntry(reopen=_reopen_wallet_home))


_register_wallet_cancel_codes()
