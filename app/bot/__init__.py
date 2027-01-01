from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware, Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.types import TelegramObject

from app.bot.chat_screen import ChatScreenMiddleware, install_screen_rules
from app.bot.dead_end_guard import DeadEndGuardMiddleware, install_dead_end_guard
from app.bot.edit_mode import EditModeMiddleware
from app.bot.entry_gate import EntryApprovalMiddleware
from app.bot.panel_history import PanelHistoryMiddleware
from app.bot.restore_gate import RestoreGateMiddleware
from app.bot.screen_replay import install_replay_guard, set_dispatcher
from app.bot.slow_updates import SlowUpdateMiddleware
from app.bot.stale_updates import StaleUpdateMiddleware
from app.bot.state_storage import PostgresStateStorage
from app.bot.screen_settings import ScreenSettingsMiddleware
from app.bot.middlewares import (
    DbSessionMiddleware,
    ErrorLogMiddleware,
    ForceJoinMiddleware,
    TermsEntryMiddleware,
    RateLimitMiddleware,
    UserMiddleware,
)
from app.config import get_settings
from app.services import bot_feedback_texts as feedback
from app.services.outbound_proxy import telegram_session
import logging

logger = logging.getLogger(__name__)


class _BlockPlatformAdminOnResellerBot(BaseMiddleware):
    """Prevent main-panel admin tools from running on reseller-owned bots."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if data.get("is_reseller_bot"):
            return None
        return await handler(event, data)



class _RequireBotOwnerPrincipal(BaseMiddleware):
    """H4 — admin routers require explicit Owner Principal (not role alone).

    Shop bots are already blocked by ``_BlockPlatformAdminOnResellerBot``.
    Callback/message tampering by non-Owner candidates is denied here.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if data.get("is_reseller_bot"):
            return None
        from app.bot.auth import bot_admin_settings_in_flow, is_bot_owner_principal

        if await bot_admin_settings_in_flow(event, data):
            return await handler(event, data)

        ok = await is_bot_owner_principal(
            data.get("session"),
            data.get("db_user"),
            is_reseller_bot=bool(data.get("is_reseller_bot")),
        )
        if not ok:
            from aiogram.types import CallbackQuery, Message

            answer = getattr(event, "answer", None)
            if isinstance(event, CallbackQuery) or (
                callable(answer) and hasattr(event, "data")
            ):
                try:
                    await event.answer(feedback.SYSTEM_OWNER_REQUIRED, show_alert=True)
                except Exception:
                    logger.debug("__call__: ignored failure", exc_info=True)
                return None
            if isinstance(event, Message):
                try:
                    await event.answer("دسترسی مالک سیستم لازم است.")
                except Exception:
                    logger.debug("__call__: ignored failure", exc_info=True)
                return None
            return None
        return await handler(event, data)


def create_bot(token: str | None = None, *, session: BaseSession | None = None) -> Bot:
    """The platform bot with its request rules; ``session`` replaces Telegram in tests."""
    settings = get_settings()
    bot = Bot(
        token=(token or settings.bot_token).strip(),
        session=session or telegram_session(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    return install_dead_end_guard(install_screen_rules(install_replay_guard(bot)))


def bot_routers() -> list[Router]:
    """Every bot router in the order the dispatcher tries them; the first matching handler wins."""
    # Imported here, as before, so importing ``app.bot`` does not load every handler module.
    from app.bot.form_wizard import router as form_wizard_router
    from app.bot.handlers import (
        admin,
        admin_backup,
        admin_broadcast_confirm,
        admin_plans,
        reseller_plan_capacity_admin,
        admin_resplan_payg,
        admin_pg_hosts,
        admin_pg_inbounds,
        admin_pg_nodes,
        admin_pg_users,
        pg_admin_roles_bot,
        pg_bulk_bot,
        pg_forms_bot,
        pg_node_usage_bot,
        pg_user_devices_bot,
        admin_points_adjust,
        admin_settings,
        admin_wallet_adjust,
        first_prices_bot,
        make_reseller_plan,
        service_hold_gate,
        reseller_plan_extra_packs_admin,
        automation_review,
        button_colors,
        broadcast_history,
        cancellation_review,
        bot_text_editor,
        catalog_row_editor,
        connection_status_admin,
        connection_status_admin_input,
        action_reason,
        menu_rows_editor,
        menu_editor_tools,
        connection_status,
        customer_orders,
        checkout_cancel,
        pay_picker_back,
        custom_service_name,
        reseller_apply_name,
        reseller_open_application,
        service_freeze,
        ticket_canned_bot,
        finance_export_bot,
        service_emergency,
        service_transfer,
        service_reservation,
        service_link_reset,
        service_telegram_proxy,
        service_plan_change,
        entry_approval,
        guide_editor,
        faq_editor,
        receipt_reason_editor,
        receipt_verifier_bot,
        start_watch,
        payment_destinations_editor,
        crypto_rate_editor,
        psp_gateway_editor,
        force_join_editor,
        bot_images_bot,
        referral_gift_bot,
        random_discount_bot,
        discount_rule_bot,
        loyalty_edit_bot,
        order_purge_bot,
        trial_reset_bot,
        server_tools_bot,
        loyalty,
        reward_gifts,
        service_gifts,
        nav_hubs,
        main_menu,
        notice_panels,
        marketing_tools,
        cashback_tools,
        sub_representatives_bot,
        child_apply_bot,
    child_packages_bot,
    child_requests_bot,
    child_terms_bot,
        assistant,
        command_center,
        command_schedules,
        command_switches,
        shop_credit_bot,
        shop_payg_prices_bot,
        payg_usage_bot,
        owner_package_bot,
        staff_plan_change_bot,
        nav_marketing,
        admin_menu_nav,
        shop_broadcast,
        payment_voids,
        payg_charge_review,
        payments,
        receipt_reject,
        plan_catalog_manage,
        psp_check,
        cardpay_pay,
        purchase_contact,
        quick_links_view,
        reply_nav,
        reseller,
        reseller_capacity_buy,
        reseller_hub,
        reseller_package,
        reseller_plans,
        shop_plan_fields,
        plan_extra_offer_bot,
        plan_start_bot,
        reseller_panel_access_bot,
        representative_capacity_bot,
        representative_check_bot,
        sub_representative_volume_bot,
        reseller_customer_tools,
        account_hold_bot,
        service_hold_bot,
        reseller_customer_services,
        reseller_settings,
        screen_editor,
        home_trial,
        service_import,
        service_import_assign_bot,
        service_search,
        service_naming,
        service_cleanup_bot,
        service_cleanup_rule_bot,
        service_shop_review_view,
        shop,
        shop_marketing_bot,
        staff_free_checkout,
        staff_audit_view,
        stuck_orders,
        queue_lists,
        receipt_queue_clear,
        subscription_lookup,
        trial_menu,
        trial_users_view,
        trust_bot,
        deposit_bot,
        deposit_delivery_bot,
        deposit_new_bot,
        deposit_review_bot,
        deposit_sale_bot,
        receipt_text_bot,
        demo_user_bot,
        inbox_bot,
        reseller_capacity_sync_bot,
        settlement_recheck_bot,
        panel_tickets_bot,
        stale_menu,
        notify_bot_open,
        owner_telegram_link,
        start,
        terms,
        support,
        faq,
        outage_board,
        outage_report,
        outage_review,
        services,
        ticket_actions,
        ticket_close,
        support_screen,
        ticket_screen,
        wallet,
    )
    from app.bot import nav_input as nav_input_mod
    from app.bot.handlers import quick_answers
    from app.bot import staff_cancel as _staff_cancel  # noqa: F401 — cancel registry
    from app.bot.handlers import guides
    from app.bot import broadcast_segments, message_button_picker
    from app.bot.handlers import channel_compose, channel_events, channel_hub
    from app.bot.handlers import channel_draft_screens, channel_post_manage, channel_publish_options

    return [
        # First: a service staff turned off refuses every customer action on it, whichever router owns it.
        service_hold_gate.router,
        # The menu editor's text input comes first: a typed button name such as «👍 کاربران» or
        # «🏡 منوی اصلی» must be saved, not read as that menu's label by the navigation below.
        # A tap on a visible menu button is passed on (see screen_editor._is_menu_tap).
        screen_editor.owner_router,
        screen_editor.shop_router,
        # Its typed names come before navigation, like the menu editor's above.
        catalog_row_editor.owner_router,
        catalog_row_editor.shop_router,
        menu_rows_editor.owner_router,
        menu_rows_editor.shop_router,
        menu_editor_tools.owner_router,
        menu_editor_tools.shop_router,
        bot_text_editor.owner_router,
        bot_text_editor.shop_router,
        # Channel membership and channel posts: no customer and no reply, so their place does not matter.
        channel_events.router,
        # A quick-answer tap only replays text into the open prompt; its place does not matter.
        quick_answers.router,
        # Before start: a /start link that reopens a notification-bot notice.
        notify_bot_open.router,
        # Before start: a /start link that binds a shop owner's real Telegram account.
        owner_telegram_link.router,
        start.router,
        terms.router,
        # Before purchase_contact: its phone step takes a contact only while the gate asks for one.
        entry_approval.router,
        connection_status.router,
        connection_status_admin.router,
        # «دریافت تست» is a menu label too; before the FSM parsers that would read it as input.
        trial_menu.router,
        # Reply-keyboard nav early so menu labels win over FSM amount parsers
        reply_nav.router,
        main_menu.router,
        notice_panels.router,
        nav_hubs.router,
        reseller_hub.router,
        nav_marketing.router,
        admin_menu_nav.router,
        marketing_tools.router,
        cashback_tools.router,
        shop_marketing_bot.router,
        sub_representatives_bot.router,
        child_packages_bot.router,
        child_requests_bot.router,
        child_terms_bot.router,
        shop_credit_bot.router,
        shop_payg_prices_bot.router,
        payg_usage_bot.owner_router,
        owner_package_bot.router,
        staff_plan_change_bot.router,
        shop_broadcast.router,
        channel_hub.router,
        channel_compose.router,
        channel_publish_options.router,
        channel_post_manage.router,
        channel_draft_screens.router,
        nav_input_mod.router,
        # Its typed query is matched before other input steps; menu labels there are search words.
        assistant.router,
        command_center.router,
        command_switches.router,
        command_schedules.router,
        connection_status_admin_input.router,
        purchase_contact.router,
        loyalty.router,
        reward_gifts.router,
        service_gifts.router,
        custom_service_name.router,
        # Before the platform's application screens: in a shop's bot the same buttons are a request to that shop.
        child_apply_bot.router,
        # Before reseller.router: its «resapply:plan:» back button must leave the name step first.
        reseller_apply_name.router,
        reseller_open_application.router,
        service_freeze.router,
        ticket_canned_bot.router,
        finance_export_bot.router,
        service_emergency.router,
        service_transfer.router,
        service_reservation.router,
        service_link_reset.router,
        service_telegram_proxy.router,
        service_plan_change.router,
        shop.router,
        staff_free_checkout.router,
        action_reason.router,
        wallet.router,
        customer_orders.router,
        checkout_cancel.router,
        pay_picker_back.router,
        service_import.router,
        service_import_assign_bot.router,
        home_trial.router,
        service_search.router,
        service_naming.router,
        subscription_lookup.router,
        services.router,
        guides.router,
        support.router,
        faq.router,
        outage_report.router,
        outage_review.router,
        outage_board.router,
        # Before ticket_actions: the ticket screens take typed messages and replies to ticket notices.
        support_screen.router,
        ticket_screen.router,
        ticket_close.router,
        ticket_actions.router,
        payments.router,
        receipt_reject.router,
        payment_voids.router,
        automation_review.router,
        cancellation_review.router,
        stuck_orders.router,
        queue_lists.router,
        receipt_queue_clear.router,
        trial_users_view.router,
        staff_audit_view.router,
        admin_broadcast_confirm.router,
        broadcast_segments.router,
        message_button_picker.router,
        quick_links_view.router,
        service_shop_review_view.router,
        payg_charge_review.router,
        service_cleanup_bot.router,
        service_cleanup_rule_bot.router,
        trust_bot.router,
        deposit_bot.router,
        deposit_new_bot.router,
        deposit_review_bot.router,
        deposit_sale_bot.router,
        deposit_delivery_bot.router,
        demo_user_bot.router,
        inbox_bot.router,
        reseller_capacity_sync_bot.router,
        settlement_recheck_bot.router,
        panel_tickets_bot.router,
        broadcast_history.router,
        psp_check.router,
        cardpay_pay.router,
        payg_usage_bot.router,
        reseller.router,
        reseller_capacity_buy.router,
        reseller_package.router,
        reseller_panel_access_bot.router,
        representative_capacity_bot.router,
        representative_check_bot.router,
        sub_representative_volume_bot.router,
        reseller_customer_tools.router,
        account_hold_bot.router,
        service_hold_bot.router,
        reseller_customer_services.router,
        shop_plan_fields.router,
        plan_extra_offer_bot.router,
        plan_start_bot.router,
        reseller_plans.router,
        plan_catalog_manage.router,
        reseller_settings.router,
        admin_settings.router,
        button_colors.owner_router,
        button_colors.shop_router,
        guide_editor.owner_router,
        guide_editor.shop_router,
        faq_editor.owner_router,
        receipt_reason_editor.owner_router,
        receipt_verifier_bot.router,
        faq_editor.shop_router,
        receipt_reason_editor.shop_router,
        start_watch.router,
        payment_destinations_editor.owner_router,
        payment_destinations_editor.shop_router,
        crypto_rate_editor.owner_router,
        crypto_rate_editor.shop_router,
        psp_gateway_editor.owner_router,
        psp_gateway_editor.shop_router,
        force_join_editor.owner_router,
        force_join_editor.shop_router,
        bot_images_bot.owner_router,
        bot_images_bot.shop_router,
        referral_gift_bot.router,
        random_discount_bot.router,
        discount_rule_bot.router,
        loyalty_edit_bot.router,
        order_purge_bot.router,
        trial_reset_bot.router,
        server_tools_bot.router,
        form_wizard_router,
        admin_backup.router,
        admin_pg_users.router,
        admin_pg_nodes.router,
        admin_pg_hosts.router,
        admin_pg_inbounds.router,
        pg_admin_roles_bot.router,
        pg_bulk_bot.router,
        pg_forms_bot.router,
        pg_node_usage_bot.router,
        pg_user_devices_bot.router,
        reseller_plan_capacity_admin.router,
        admin_plans.router,
        admin_resplan_payg.router,
        reseller_plan_extra_packs_admin.router,
        # Before admin.router so adjust callbacks and FSM win over the large admin module.
        admin_wallet_adjust.router,
        admin_points_adjust.router,
        first_prices_bot.router,
        make_reseller_plan.router,
        admin.router,
        # Receipt texts of card transfers; the last-resort handler below answers any other text.
        receipt_text_bot.router,
        stale_menu.router,
    ]


def create_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=PostgresStateStorage())
    dp.update.outer_middleware(StaleUpdateMiddleware())
    dp.update.outer_middleware(RestoreGateMiddleware())
    dp.update.middleware(SlowUpdateMiddleware())
    dp.update.middleware(ErrorLogMiddleware())
    dp.update.middleware(RateLimitMiddleware())
    dp.update.middleware(DbSessionMiddleware())
    dp.update.middleware(UserMiddleware())
    # After the shop is known: back buttons built without settings use this bot's own.
    dp.update.middleware(ScreenSettingsMiddleware())
    # Before the join and terms gates, so their prompts are tidied like any other screen.
    dp.update.middleware(ChatScreenMiddleware())
    # Inside the chat tidy-up: a buttonless answer gets «بازگشت» before older messages are swept.
    dp.update.middleware(DeadEndGuardMiddleware())
    dp.update.middleware(ForceJoinMiddleware())
    dp.update.middleware(TermsEntryMiddleware())
    # After the join and terms gates: a customer first joins and agrees, then waits for approval.
    dp.update.middleware(EntryApprovalMiddleware())
    dp.update.middleware(EditModeMiddleware())
    dp.update.middleware(PanelHistoryMiddleware())

    for router in bot_routers():
        dp.include_router(router)
    set_dispatcher(dp)
    from app.bot.handlers import (
        admin,
        admin_backup,
        admin_plans,
        reseller_plan_capacity_admin,
        admin_resplan_payg,
        admin_pg_hosts,
        admin_pg_inbounds,
        admin_pg_nodes,
        admin_pg_users,
        pg_admin_roles_bot,
        pg_bulk_bot,
        pg_forms_bot,
        pg_node_usage_bot,
        pg_user_devices_bot,
        admin_points_adjust,
        admin_settings,
        admin_wallet_adjust,
        button_colors,
        connection_status_admin,
        first_prices_bot,
        make_reseller_plan,
        connection_status_admin_input,
        catalog_row_editor,
        guide_editor,
        faq_editor,
        receipt_reason_editor,
        receipt_verifier_bot,
        start_watch,
        payment_destinations_editor,
        crypto_rate_editor,
        psp_gateway_editor,
        force_join_editor,
        bot_images_bot,
        server_tools_bot,
        reseller_plan_extra_packs_admin,
        screen_editor,
        menu_rows_editor,
        menu_editor_tools,
        bot_text_editor,
    )


    block = _BlockPlatformAdminOnResellerBot()
    owner_gate = _RequireBotOwnerPrincipal()
    for r in (
        admin.router,
        first_prices_bot.router,
        make_reseller_plan.router,
        admin_points_adjust.router,
        admin_backup.router,
        admin_settings.router,
        admin_wallet_adjust.router,
        button_colors.owner_router,
        guide_editor.owner_router,
        faq_editor.owner_router,
        receipt_reason_editor.owner_router,
        receipt_verifier_bot.router,
        start_watch.router,
        payment_destinations_editor.owner_router,
        crypto_rate_editor.owner_router,
        server_tools_bot.router,
        psp_gateway_editor.owner_router,
        force_join_editor.owner_router,
        bot_images_bot.owner_router,
        screen_editor.owner_router,
        catalog_row_editor.owner_router,
        menu_rows_editor.owner_router,
        menu_editor_tools.owner_router,
        bot_text_editor.owner_router,
        admin_plans.router,
        reseller_plan_capacity_admin.router,
        admin_resplan_payg.router,
        reseller_plan_extra_packs_admin.router,
        connection_status_admin.router,
        connection_status_admin_input.router,
    ):
        r.message.middleware(block)
        r.callback_query.middleware(block)
        r.message.middleware(owner_gate)
        r.callback_query.middleware(owner_gate)
    # Phase 4G — migrated PG families: shop-bot block only (Principal gate inside handlers).
    for r in (
        admin_pg_users.router,
        admin_pg_nodes.router,
        admin_pg_hosts.router,
        admin_pg_inbounds.router,
        pg_admin_roles_bot.router,
        pg_bulk_bot.router,
        pg_forms_bot.router,
        pg_node_usage_bot.router,
        pg_user_devices_bot.router,
    ):
        r.message.middleware(block)
        r.callback_query.middleware(block)
    return dp
