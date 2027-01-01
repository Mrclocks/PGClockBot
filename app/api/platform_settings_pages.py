"""The owner's settings page: one form per tab, and the bot menu order."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.bot_view import bot_view
from app.api.first_lists import first_lists
from app.api.guide_media_pages import PLATFORM_BASE as GUIDE_MEDIA_PLATFORM_BASE
from app.api.guide_media_pages import guides_media_view
from app.api.notify_bot_pages import notify_bot_context
from app.api.old_links_settings_pages import old_links_view
from app.api.safe_next import safe_internal_next
from app.config import DATA_DIR, get_settings, normalize_pg_base_url, normalize_pg_subscription_path
from app.services.alert_thresholds import normalize_threshold_form
from app.services.backup_schedule import nightly_backup_slot
from app.services.backup_settings import apply_backup_retention, normalize_backup_payload
from app.services.blupal_webhook import webhook_url as blupal_webhook_url
from app.services.bot_link import settings_bot_status
from app.services.card_auto_webhook import webhook_url as card_auto_webhook_url
from app.services.chat_cleanup_config import chat_cleanup_payload
from app.services.connection_guides import prune_guide_media, serialize_submitted_guides
from app.services.crypto_rate_rules import normalize_rules_form
from app.services.trial_limits import normalize_trial_quota_form
from app.services.gateway_enable_checks import payment_tab_error
from app.services.image_signatures import matches_image_extension
from app.services.main_menu_items import SHOW_SHOP_SETTING, TEXT_SHOP_HIDDEN_MEANS, check_menu_order, with_shop_item
from app.services.maintenance import REPAIR_PATH, REPAIR_STATUS_PATH, repair_group
from app.services.miniapp_main_app import platform_main_app_guide
from app.services.mobile_bar import load_bar_form
from app.services.numbers import to_fa_digits
from app.services.panel_brand import (
    load_own_values,
)
from app.services.panel_switch import check_same_panel, checked_pg_username
from app.services.pg_connection_form import (
    PgConnectionError,
    check_web_port,
    connection_changed,
    resolve_pg_credentials,
    verify_pg_login,
)
from app.services.plan_scope import normalize_plan_scopes, scope_selection
from app.services.reseller_bots import schedule_shop_menu_sync
from app.services.restore_decisions import ask_again_on_new_panel
from app.services.security_policy import (
    UnsafePgUrlError,
    assert_safe_pg_base_url,
)
from app.services.service_actions_page import (
    SERVICE_ACTION_TABS,
    normalize_service_action_values,
    service_actions_context,
)
from app.services.rich_text import merge_rich_settings_on_save
from app.services.setting_defaults import RESET_QUESTIONS
from app.services.setting_text_check import check_changed_texts
from app.services.settings_hub import (
    SYSTEM_LIST_TAB,
)
from app.services.settings_button_labels import SHOP_ONLY_GROUP
from app.services.settings_tab_groups import (
    area_page_tab,
    group_settings_tabs,
    resolve_merged_tab,
    settings_area,
    tabs_with_page_tabs,
)
from app.services.setup_wizard import (
    ensure_web_secret,
    normalize_webhook_base_url,
    normalize_webhook_path,
    resolve_bot_update_mode,
    update_env_keys,
)
from app.services.subscription_address import current_subscription_address
from app.services.state_cards import backup_card, bot_link_card, certificate_card
from app.services.system_health import check_pasarguard
from app.services.users import (
    PANEL_SETTINGS_KEYS,
    PANEL_SETTINGS_TABS,
    SETTING_GROUPS,
    SETTINGS_DOMAIN_REDIRECTS,
    SETTINGS_TABS,
    TAB_SETTING_GROUPS,
    get_all_settings,
    set_settings_bulk,
)
from app.services.user_errors import domain_error_text
from app.services.variza_webhook import webhook_url as variza_webhook_url
from app.services.webhook_watch import SUGGEST_POLLING, WEBHOOK_CHECK_MINUTES, last_webhook_health, verify_main_bot_token

logger = logging.getLogger(__name__)


def register_platform_settings_pages(app: FastAPI, *, render, get_db, require_admin) -> None:  # noqa: C901 - moved unchanged; simplifying it is separate work
    @app.get("/menu-layout", response_class=HTMLResponse)
    async def menu_layout_page(staff: dict = Depends(require_admin)):
        return RedirectResponse("/settings?tab=menu", status_code=303)

    @app.post("/menu-layout")
    async def menu_layout_save(
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        return await _menu_layout_answer(session, await request.form())

    def _menu_tab_context(values: dict) -> dict:
        from app.bot.keyboards import DEFAULT_ACTIVE_MENU_ORDER, DEFAULT_MENU_ORDER

        order_raw = values.get("menu_order") or ",".join(DEFAULT_ACTIVE_MENU_ORDER)
        order = [p.strip() for p in order_raw.split(",") if p.strip()]
        order = [k for k in order if k in DEFAULT_MENU_ORDER]
        order = with_shop_item(order, values.get(SHOW_SHOP_SETTING))
        catalog_meta = {
            "connection_status": {"label": "وضعیت اتصال", "required": False},
            "shop": {"label": "خرید سرویس", "required": False},
            "trial": {"label": "دریافت تست", "required": False},
            "services": {"label": "سرویس‌های من", "required": False},
            "wallet": {"label": "کیف پول", "required": False},
            "support": {"label": "پشتیبانی", "required": False},
            "loyalty": {"label": "باشگاه مشتریان", "required": False},
            "reseller_apply": {"label": "درخواست نمایندگی", "required": False},
        }
        # Migrate legacy referral → loyalty for DnD UI
        if "referral" in order and "loyalty" not in order:
            order = ["loyalty" if k == "referral" else k for k in order]
        order = [k for k in order if k != "referral"]
        items = []
        for key in order:
            meta = catalog_meta.get(key)
            if not meta:
                continue
            items.append(
                {
                    "key": key,
                    "label": meta["label"],
                    "required": meta["required"],
                }
            )
        pool = []
        for key in DEFAULT_MENU_ORDER:
            if key not in order:
                meta = catalog_meta.get(key)
                if not meta:
                    continue
                pool.append(
                    {
                        "key": key,
                        "label": meta["label"],
                        "required": False,
                    }
                )
        return {"items": items, "pool": pool, "order_csv": ",".join(order), "default_order": DEFAULT_ACTIVE_MENU_ORDER,
                "shop_hidden_means": TEXT_SHOP_HIDDEN_MEANS}

    async def _save_menu_layout(session: AsyncSession, form, *, reseller_id: int | None = None) -> None:
        from app.bot.keyboards import DEFAULT_MENU_ORDER, sync_show_flags_for_order

        order = [p.strip() for p in str(form.get("menu_order") or "").split(",") if p.strip()]
        order = [k for k in order if k in DEFAULT_MENU_ORDER]
        if reseller_id is not None:
            order = [k for k in order if k != "reseller_apply"]
        check_menu_order(order)
        layout = str(form.get("menu_layout") or "compact").strip()
        payload = {"menu_order": ",".join(order)}
        if layout in {"classic", "compact"}:
            payload["menu_layout"] = layout
        # nav_mode classic removed — always inline (Option B)
        payload["nav_mode"] = "inline"
        payload.update(sync_show_flags_for_order(order))
        payload.update(chat_cleanup_payload(form))
        # miniapp is welcome-inline only — never a DnD / ReplyKeyboard item
        payload["show_miniapp"] = "0"
        if reseller_id is not None:
            payload["show_reseller_apply"] = "0"
        # The resellers' Mini App switch lives on the «مینی‌اپ» tab now (miniapp_brand_pages).
        await set_settings_bulk(session, payload, reseller_id=reseller_id)
        if reseller_id is None:
            schedule_shop_menu_sync()

    async def _menu_layout_answer(session: AsyncSession, form) -> RedirectResponse:
        try:
            await _save_menu_layout(session, form)
        except ValueError as exc:
            return RedirectResponse("/settings?tab=menu&err=" + quote(domain_error_text(exc)), status_code=303)
        return RedirectResponse("/settings?tab=menu&saved=1", status_code=303)

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page(  # noqa: C901 - moved unchanged; simplifying it is separate work
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.notifications import PLATFORM_NOTIFY_PREFS, get_notify_prefs
        from app.services.updates import clear_update_cache, local_version

        tab = resolve_merged_tab((request.query_params.get("tab") or "welcome").strip())
        tab, area_key, is_area_list = area_page_tab(tab)
        if tab == SYSTEM_LIST_TAB:
            # The system settings list renders over the first system page's context (settings.html).
            tab = PANEL_SETTINGS_TABS[0][0]
        valid = {t[0] for t in SETTINGS_TABS} | PANEL_SETTINGS_KEYS
        if tab in SETTINGS_DOMAIN_REDIRECTS:
            dest = SETTINGS_DOMAIN_REDIRECTS[tab]
            from urllib.parse import urlencode
            extra = {}
            for k in ("ok", "err", "saved", "msg"):
                if request.query_params.get(k):
                    extra[k] = request.query_params.get(k)
            if extra:
                sep = "&" if "?" in dest else "?"
                dest = dest + sep + urlencode(extra)
            return RedirectResponse(dest, status_code=303)
        if tab == "users":
            return RedirectResponse("/settings?tab=naming", status_code=303)
        if tab == "security":
            return RedirectResponse("/security", status_code=303)
        if tab not in valid:
            tab = "welcome"

        values = await get_all_settings(session)
        tab_groups = [name for name in TAB_SETTING_GROUPS.get(tab, []) if name != SHOP_ONLY_GROUP]
        groups = {name: SETTING_GROUPS[name] for name in tab_groups if name in SETTING_GROUPS}
        # Texts edited in the bot may be packed with premium emoji; fields show their plain text.
        from app.services.rich_text import prepare_settings_values_for_web

        values = prepare_settings_values_for_web(values)

        if tab == "guides":
            from app.services.connection_guides import (
                default_connection_guides,
                parse_connection_guides,
                serialize_connection_guides,
            )

            guides = parse_connection_guides(values.get("connection_guides"))
            if not guides:
                values["connection_guides"] = serialize_connection_guides(
                    default_connection_guides()
                )

        if tab == "colors":
            from app.services.payment_destinations import enrich_payment_settings

            values = enrich_payment_settings(values)

        # Bot settings tabs only in horizontal nav; panel tabs use sidebar.
        page_tabs = SETTINGS_TABS if tab not in PANEL_SETTINGS_KEYS else []

        ctx: dict = {
            "staff": staff,
            "blupal_webhook_url": blupal_webhook_url(0) if tab == "payment" else "",
            "card_auto_webhook_url": card_auto_webhook_url(None) if tab == "payment" else "",
            "variza_webhook_url": variza_webhook_url(0) if tab == "payment" else "",
            "values": values,
            "groups": groups,
            "tab_groups": tab_groups,
            "tabs": page_tabs,
            "tab_nav": group_settings_tabs(
                tabs_with_page_tabs(page_tabs, staff) if page_tabs else [], tab, area=area_key
            ),
            "tab": tab,
            "settings_area": settings_area(area_key, base="/settings", bot_title="تنظیمات ربات"),
            "is_area_list": is_area_list,
            "is_panel_settings": tab in PANEL_SETTINGS_KEYS,
            "panel_tab_label": dict(PANEL_SETTINGS_TABS).get(tab),
            "reset_question": RESET_QUESTIONS.get(tab, ""),
            "saved": request.query_params.get("saved") == "1",
            "saved_msg": request.query_params.get("msg") or "",
        }
        if tab == "guides":
            ctx["guides_media"] = await guides_media_view(session, GUIDE_MEDIA_PLATFORM_BASE, reseller_id=None)
            ctx["guides_media_base"] = GUIDE_MEDIA_PLATFORM_BASE
        # Single flash above page title (base.html) — avoid below-title duplicates
        if request.query_params.get("saved") == "1":
            ctx["flash_ok"] = request.query_params.get("msg") or "ذخیره شد."
        elif request.query_params.get("ok"):
            ctx["flash_ok"] = request.query_params.get("ok")
        if request.query_params.get("err"):
            ctx["flash_err"] = request.query_params.get("err")

        ctx.update(await first_lists(session, staff, tab))
        if tab in {"menu", "welcome"}:
            ctx["bot_view"] = bot_view(values, for_shop=False)
        if tab == "menu":
            ctx.update(_menu_tab_context(values))
        elif tab in {"terms", "limits", "guides"}:
            from app.services.button_styles import STYLE_OPTIONS

            ctx["style_options"] = STYLE_OPTIONS
        elif tab == "colors":
            from app.services.button_styles import (
                STYLE_OPTIONS,
                build_dynamic_color_summary,
                colors_page_grouped_sections,
            )
            from app.services.payment_destinations import (
                enrich_payment_settings,
                parse_payment_cards,
                parse_payment_crypto_wallets,
                parse_payment_gateways,
            )
            from app.services.support_contacts import parse_support_contacts

            pay_ui = enrich_payment_settings(values)
            ctx["colors_page_sections"] = colors_page_grouped_sections()
            ctx["style_options"] = STYLE_OPTIONS
            ctx["dynamic_color_rows"] = build_dynamic_color_summary(
                values,
                support_contacts=parse_support_contacts(values.get("support_contacts")),
                payment_cards=parse_payment_cards(pay_ui.get("payment_cards")),
                payment_gateways=parse_payment_gateways(pay_ui.get("payment_gateways")),
                payment_crypto_wallets=parse_payment_crypto_wallets(
                    pay_ui.get("payment_crypto_wallets")
                ),
            )
        elif tab in SERVICE_ACTION_TABS:
            ctx.update(await service_actions_context(session, None))
        elif tab == "notifications":
            prefs = await get_notify_prefs(session)
            ctx["notify_prefs"] = prefs
            ctx["notify_items"] = PLATFORM_NOTIFY_PREFS
            ctx.update(await notify_bot_context(session, prefs))
        elif tab == "daily_report":
            from app.services.daily_report import (
                ACTOR_OWNER,
                DEFAULT_REPORT_TEMPLATE,
                metric_groups_for_ui,
                parse_metric_keys,
            )

            actor = ACTOR_OWNER
            ctx["daily_report_actor"] = actor
            ctx["daily_report_metric_groups"] = metric_groups_for_ui(actor)
            ctx["daily_report_enabled_metrics"] = parse_metric_keys(
                values.get("admin_daily_report_metrics"), actor=actor
            )
            if not (values.get("admin_daily_report_template") or "").strip():
                values["admin_daily_report_template"] = DEFAULT_REPORT_TEMPLATE
        elif tab == "update":
            from app.services.panel_update import clear_idle_status, update_page_context
            from app.services.updates import clear_update_cache

            # Always re-check GitHub on the update tab (CDN + in-process cache
            # otherwise hide a just-published release for several minutes).
            clear_update_cache()
            # Success flash after confirmed restart — wipe progress UI
            if request.query_params.get("ok"):
                clear_idle_status()
            ctx.update(await update_page_context(force_check=True))
            ctx |= {"repair_groups": (await repair_group(),), "repair_path": REPAIR_PATH, "repair_status_path": REPAIR_STATUS_PATH}
        elif tab == "pwa":
            from app.services.pwa import load_pwa_settings

            ctx["pwa"] = await load_pwa_settings(session)
            ctx["mobile_bar"] = await load_bar_form(session)
            ctx["brand_values"] = await load_own_values(session, None)
            ctx["brand_form_action"] = "/panel-brand"
        elif tab == "backup":
            from app.services.backup import (
                RESTORE_CONFIRM_PHRASE,
                clear_idle_restore_status,
                database_label,
                list_backups,
                read_restore_notice,
                resolve_stale_restore_status,
            )

            if request.query_params.get("ok"):
                clear_idle_restore_status()
            ctx["backups"] = list_backups()
            now = datetime.now(timezone.utc)
            ctx["card"] = backup_card(ctx["backups"], nightly=nightly_backup_slot(values, now), now=now)
            ctx["restore_status"] = resolve_stale_restore_status()
            ctx["restore_warnings"] = read_restore_notice()
            ctx["restore_confirm_phrase"] = RESTORE_CONFIRM_PHRASE
            ctx["local_version"] = local_version()
            ctx["db_label"] = database_label()
            # values already loaded above — do not re-import get_all_settings
            # (that would shadow the module-level name and 500 every settings tab).
            names = TAB_SETTING_GROUPS.get("backup") or []
            ctx["backup_schedule_groups"] = {
                name: SETTING_GROUPS[name] for name in names if name in SETTING_GROUPS
            }
        elif tab == "general":
            from app.services.setup_wizard import current_setup_values

            ctx["env_values"] = current_setup_values()
        elif tab == "bot":
            from app.services.setup_wizard import current_setup_values

            env_values = current_setup_values()
            ctx["env_values"] = env_values
            token = env_values.get("BOT_TOKEN") or ""
            ctx["bot_status"] = await settings_bot_status(token)
            ctx["bot_token_masked"] = (
                ("••••" + token[-6:]) if len(token) > 8 else ("••••" if token else "")
            )
            wh_base = env_values.get("WEBHOOK_URL") or ""
            wh_path = env_values.get("WEBHOOK_PATH") or "/telegram/webhook"
            ctx["bot_update_mode"] = env_values.get("BOT_UPDATE_MODE") or (
                "webhook" if wh_base else "polling"
            )
            ctx["webhook_full_url"] = (wh_base + wh_path) if wh_base else ""
            ctx["webhook_health"] = last_webhook_health()
            ctx["card"] = bot_link_card(ctx["bot_status"], await check_pasarguard(), ctx["webhook_health"])
            ctx["webhook_trouble_text"] = SUGGEST_POLLING
            ctx["subscription_address"] = await current_subscription_address(session)
            ctx["webhook_check_minutes"] = to_fa_digits(WEBHOOK_CHECK_MINUTES)
        elif tab == "links":
            from app.services.quick_links import build_magic_links_context

            ctx.update(await build_magic_links_context(session, staff))
        elif tab == "ssl":
            from urllib.parse import urlparse

            from app.services.setup_wizard import current_setup_values
            from app.services.ssl_certs import cert_status, normalize_domain

            st = cert_status()
            if not st.get("domain"):
                pub = (current_setup_values().get("PUBLIC_BASE_URL") or "").strip()
                if pub:
                    host = urlparse(pub if "://" in pub else f"https://{pub}").hostname or ""
                    st["domain"] = normalize_domain(host)
            ctx["ssl"] = st
            ctx["card"] = certificate_card(st, datetime.now(timezone.utc))
            ctx["old_links"] = await old_links_view(session)
        elif tab == "miniapp":
            ctx["miniapp_url"] = get_settings().miniapp_url
            ctx["main_app"] = await platform_main_app_guide()
        elif tab == "appearance":
            from app.services.bot_appearance import load_appearance_context
            from app.services.setup_wizard import current_setup_values

            env_values = current_setup_values()
            token = (env_values.get("BOT_TOKEN") or "").strip()
            uname = (env_values.get("BOT_USERNAME") or "").strip()
            ctx.update(
                await load_appearance_context(
                    session, token=token, fallback_username=uname
                )
            )

        return render(request, "settings.html", ctx)

    @app.post("/settings")
    async def settings_save(  # noqa: C901 - moved unchanged; simplifying it is separate work
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        import uuid

        from starlette.datastructures import UploadFile

        from app.services.screen_titles import SCREEN_TEXT_TAB, validate_screen_text_settings
        from app.services.users import (
            IMAGE_KEYS,
            PLAN_SCOPE_KEYS,
            SECRET_KEYS,
            TOGGLE_KEYS,
            default_values_for_keys,
            keys_for_tab,
            should_keep_secret_value,
        )

        tab = (request.query_params.get("tab") or "welcome").strip()
        form = await request.form()

        if tab == "pasarguard":
            from fastapi.responses import JSONResponse

            from app.services.pasarguard import reset_pg
            from app.services.pg_access import clear_platform_pg_capability_cache
            from app.services.setup_wizard import current_setup_values

            ajax = str(form.get("ajax") or "") == "1"
            action = str(form.get("action") or "save")

            def pg_result(ok: bool, message: str, *, code: int = 200):
                if ajax:
                    return JSONResponse({"ok": ok, "message" if ok else "error": message}, status_code=code)
                return RedirectResponse("/settings?tab=pasarguard&" + ("ok=" if ok else "err=") + quote(message), status_code=303)

            if action not in {"save", "test"}:
                return pg_result(False, "عملیات نامعتبر است", code=400)
            current = current_setup_values()
            try:
                base = await asyncio.to_thread(assert_safe_pg_base_url, str(form.get("PG_BASE_URL") or ""))
                sub_path = normalize_pg_subscription_path(str(form.get("PG_SUBSCRIPTION_PATH") or "/sub"))
            except (ValueError, UnsafePgUrlError) as exc:
                return pg_result(False, str(exc), code=400)
            # One sign-in method; the login is checked before saving, so a refused one never reaches .env.
            try:
                credentials = resolve_pg_credentials(
                    method=str(form.get("PG_AUTH_METHOD") or ""), username=str(form.get("PG_USERNAME") or ""),
                    password=str(form.get("PG_PASSWORD") or ""), api_key=str(form.get("PG_API_KEY") or ""),
                    saved=current,
                )
                username = await verify_pg_login(credentials, base_url=base)
                if action == "save" and connection_changed(credentials, base, current):
                    await check_same_panel(
                        session, credentials, base_url=base, allow_other_panel=form.get("allow_other_panel"),
                    )
            except PgConnectionError as exc:
                return pg_result(False, str(exc), code=400)
            if action == "test":
                return pg_result(True, f"اتصال پاسارگارد موفق است؛ مسیر سابسکریپشن: {sub_path}/")
            update_env_keys({
                "PG_BASE_URL": base, "PG_SUBSCRIPTION_PATH": sub_path,
                "PG_USERNAME": username, "PG_PASSWORD": credentials.password,
                "PG_API_KEY": credentials.api_key,
            })
            await ask_again_on_new_panel(
                old_address=normalize_pg_base_url(str(current.get("PG_BASE_URL") or "").strip()), new_address=base,
            )
            get_settings.cache_clear()
            reset_pg()
            clear_platform_pg_capability_cache()
            return pg_result(True, "تنظیمات اتصال پاسارگارد ذخیره و اعمال شد")

        if tab == "ssl":
            from app.services.ssl_certs import (
                disable_https,
                enable_https,
                is_valid_domain,
                normalize_domain,
                read_meta,
                start_issue_job,
                write_meta,
            )

            action = str(form.get("action") or "issue").strip()
            domain = normalize_domain(str(form.get("domain") or ""))
            email = str(form.get("acme_email") or "").strip()
            # The Mini App's own domain; blank or «same as the panel» keeps the panel's.
            same_miniapp = str(form.get("miniapp_same_domain") or "") in {"1", "on", "true", "yes"}
            miniapp_domain = "" if same_miniapp else normalize_domain(str(form.get("miniapp_domain") or ""))
            if miniapp_domain == domain:
                miniapp_domain = ""

            if action == "enable":
                # Enable only applies the cert already on disk. Switching domains
                # requires a successful issue first — never flip PUBLIC_BASE_URL
                # to a hostname the live cert does not cover.
                meta = read_meta()
                active = normalize_domain(
                    meta.get("domain") or meta.get("host") or meta.get("panel_domain") or ""
                )
                if domain and is_valid_domain(domain) and active and domain != active:
                    return RedirectResponse(
                        "/settings?tab=ssl&err="
                        + quote(
                            "برای تعویض دامنه ابتدا «دریافت گواهی» را بزنید. "
                            "فعال‌سازی HTTPS فقط برای دامنه‌ای است که گواهی‌اش صادر شده."
                        ),
                        status_code=303,
                    )
                result = enable_https(restart=True)
                if not result.get("ok"):
                    return RedirectResponse(
                        "/settings?tab=ssl&err=" + quote(str(result.get("error") or "خطا")[:400]),
                        status_code=303,
                    )
                return RedirectResponse("/settings?tab=ssl", status_code=303)

            if action == "disable":
                result = disable_https(restart=True)
                if not result.get("ok"):
                    return RedirectResponse(
                        "/settings?tab=ssl&err=" + quote(str(result.get("error") or "خطا")[:400]),
                        status_code=303,
                    )
                return RedirectResponse(
                    "/settings?tab=ssl&ok=" + quote("HTTPS غیرفعال شد — ری‌استارت…"),
                    status_code=303,
                )

            if not is_valid_domain(domain):
                return RedirectResponse(
                    "/settings?tab=ssl&err=" + quote("دامنه نامعتبر است"),
                    status_code=303,
                )
            if miniapp_domain and not is_valid_domain(miniapp_domain):
                return RedirectResponse(
                    "/settings?tab=ssl&err=" + quote("دامنهٔ مینی‌اپ نامعتبر است"),
                    status_code=303,
                )
            if not email or "@" not in email:
                return RedirectResponse(
                    "/settings?tab=ssl&err=" + quote("ایمیل معتبر لازم است"),
                    status_code=303,
                )
            # Do NOT commit domain/panel_domain/public_https until issue succeeds.
            # Premature write left HTTPS=on + old cert + new hostname (browser
            # domain mismatch) when Let's Encrypt failed after a domain switch.
            meta = read_meta()
            meta["pending_domain"] = domain
            meta["pending_email"] = email
            meta["pending_miniapp_domain"] = miniapp_domain
            meta["last_error"] = None
            write_meta(meta)
            force = action == "renew"
            result = start_issue_job(domain=domain, email=email, force=force, miniapp_domain=miniapp_domain)
            if not result.get("ok"):
                meta = read_meta()
                meta.pop("pending_domain", None)
                meta.pop("pending_email", None)
                meta.pop("pending_miniapp_domain", None)
                write_meta(meta)
                return RedirectResponse(
                    "/settings?tab=ssl&err=" + quote(str(result.get("error") or "خطا")[:400]),
                    status_code=303,
                )
            return RedirectResponse("/settings?tab=ssl&working=1", status_code=303)

        if tab == "bot":
            from fastapi.responses import JSONResponse

            from app.runtime import BOOT_ID
            from app.services.pasarguard import reset_pg
            from app.services.service_control import schedule_panel_restart
            from app.services.setup_wizard import current_setup_values, parse_admin_ids

            ajax = str(form.get("ajax") or "").strip() == "1"
            preview = str(form.get("preview") or "").strip() == "1"
            confirmed = str(form.get("confirm_restart") or "").strip() == "1"

            def _bot_err(msg: str, *, code: int = 400, confirm: str | None = None):
                if ajax or preview:
                    return JSONResponse(
                        {"ok": False, "error": msg, "needs_confirm": False, "confirm": confirm},
                        status_code=code,
                    )
                return RedirectResponse(
                    "/settings?tab=bot&err=" + quote(msg),
                    status_code=303,
                )

            token = str(form.get("BOT_TOKEN") or "").strip()
            uname = str(form.get("BOT_USERNAME") or "").strip().lstrip("@")
            ids_raw = str(form.get("ADMIN_IDS") or "").strip()
            pg_base = normalize_pg_base_url(str(form.get("PG_BASE_URL") or "").strip())
            if pg_base:
                try:
                    pg_base = await asyncio.to_thread(assert_safe_pg_base_url, pg_base)
                except UnsafePgUrlError as exc:
                    return _bot_err(str(exc))
            update_mode_raw = str(form.get("BOT_UPDATE_MODE") or "").strip().lower()
            webhook_url_raw = str(form.get("WEBHOOK_URL") or "").strip()
            webhook_path_raw = str(form.get("WEBHOOK_PATH") or "").strip()
            current = current_setup_values()
            # Web/public fields live on panel «عمومی» — keep current values here.
            web_port = str(current.get("WEB_PORT") or "9000").strip()
            public_base = str(current.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
            currency = str(current.get("CURRENCY") or "تومان").strip() or "تومان"
            try:
                pg_sub_path = normalize_pg_subscription_path(
                    str(form.get("PG_SUBSCRIPTION_PATH") or current.get("PG_SUBSCRIPTION_PATH") or "/sub")
                )
            except ValueError as exc:
                return _bot_err(str(exc))
            if not token:
                token = (current.get("BOT_TOKEN") or "").strip()
            if not token or not uname or not ids_raw or not pg_base:
                return _bot_err("همه فیلدهای الزامی را پر کنید")
            try:
                pg_credentials = resolve_pg_credentials(
                    method=str(form.get("PG_AUTH_METHOD") or ""), username=str(form.get("PG_USERNAME") or ""),
                    password=str(form.get("PG_PASSWORD") or ""), api_key=str(form.get("PG_API_KEY") or ""),
                    saved=current,
                )
                if pg_base != normalize_pg_base_url(str(current.get("PG_BASE_URL") or "").strip()):
                    # Asked when the address changes; a clash the operator already accepted is not asked again.
                    check_web_port(int(web_port), pg_base, allow_same_port=form.get("allow_same_port"))
                pg_user = await checked_pg_username(
                    session, pg_credentials, base_url=pg_base, saved=current, allow_other_panel=form.get("allow_other_panel"),
                )
            except PgConnectionError as exc:
                return _bot_err(str(exc), confirm=exc.confirm)
            except ValueError:
                return _bot_err("پورت نامعتبر است")
            pg_pass, pg_api_key = pg_credentials.password, pg_credentials.api_key
            if token != str(current.get("BOT_TOKEN") or "").strip():
                # Checked before anything is written: a mistyped token no longer restarts into a dead bot.
                try:
                    uname = await verify_main_bot_token(session, token)
                except ValueError as exc:
                    return _bot_err(str(exc))
            try:
                ids = parse_admin_ids(ids_raw)
            except ValueError:
                return _bot_err("آیدی ادمین‌ها نامعتبر است")
            if not ids:
                return _bot_err("حداقل یک آیدی ادمین لازم است")
            try:
                port_n = int(web_port)
                if port_n < 1 or port_n > 65535:
                    raise ValueError
            except ValueError:
                return _bot_err("پورت نامعتبر است")
            try:
                update_mode, webhook_base, webhook_path = resolve_bot_update_mode(
                    mode=update_mode_raw or current.get("BOT_UPDATE_MODE"),
                    webhook_url=webhook_url_raw,
                    webhook_path=webhook_path_raw or current.get("WEBHOOK_PATH"),
                    public_base_url=public_base,
                )
            except ValueError as exc:
                return _bot_err(str(exc))

            admin_ids_norm = ",".join(str(i) for i in ids)
            payload = {
                "BOT_TOKEN": token,
                "BOT_USERNAME": uname,
                "ADMIN_IDS": admin_ids_norm,
                "PG_BASE_URL": pg_base,
                "PG_SUBSCRIPTION_PATH": pg_sub_path,
                "PG_USERNAME": pg_user,
                "PG_PASSWORD": pg_pass,
                "PG_API_KEY": pg_api_key,
                "WEB_PORT": str(port_n),
                "PUBLIC_BASE_URL": public_base,
                "CURRENCY": currency,
                "WEBHOOK_URL": webhook_base,
                "WEBHOOK_PATH": webhook_path,
            }
            try:
                current_admin_ids = ",".join(
                    str(i) for i in parse_admin_ids(current.get("ADMIN_IDS") or "")
                )
            except ValueError:
                current_admin_ids = str(current.get("ADMIN_IDS") or "").strip()
            current_norm = {
                "BOT_TOKEN": str(current.get("BOT_TOKEN") or "").strip(),
                "BOT_USERNAME": str(current.get("BOT_USERNAME") or "").strip().lstrip("@"),
                "ADMIN_IDS": current_admin_ids,
                "PG_BASE_URL": normalize_pg_base_url(str(current.get("PG_BASE_URL") or "").strip()),
                "PG_SUBSCRIPTION_PATH": normalize_pg_subscription_path(current.get("PG_SUBSCRIPTION_PATH")),
                "PG_USERNAME": str(current.get("PG_USERNAME") or "").strip(),
                "PG_PASSWORD": str(current.get("PG_PASSWORD") or "").strip(),
                "PG_API_KEY": str(current.get("PG_API_KEY") or "").strip(),
                "WEB_PORT": str(current.get("WEB_PORT") or "9000").strip(),
                "PUBLIC_BASE_URL": str(current.get("PUBLIC_BASE_URL") or "").strip().rstrip("/"),
                "CURRENCY": str(current.get("CURRENCY") or "تومان").strip() or "تومان",
                "WEBHOOK_URL": normalize_webhook_base_url(current.get("WEBHOOK_URL")),
                "WEBHOOK_PATH": normalize_webhook_path(
                    current.get("WEBHOOK_PATH") or "/telegram/webhook"
                ),
            }
            needs_restart = any(
                str(payload.get(k) or "").strip() != str(current_norm.get(k) or "").strip()
                for k in payload
            )

            if preview:
                return JSONResponse(
                    {
                        "ok": True,
                        "needs_restart": needs_restart,
                        "bot_update_mode": update_mode,
                        "webhook_full_url": (webhook_base + webhook_path) if webhook_base else "",
                    }
                )

            if needs_restart and ajax and not confirmed:
                return JSONResponse(
                    {
                        "ok": False,
                        "needs_confirm": True,
                        "needs_restart": True,
                        "error": "برای اعمال این تغییرات ری‌استارت سرویس لازم است",
                        "bot_update_mode": update_mode,
                        "webhook_full_url": (webhook_base + webhook_path) if webhook_base else "",
                    }
                )

            if not needs_restart:
                if ajax:
                    return JSONResponse(
                        {
                            "ok": True,
                            "restarting": False,
                            "changed": False,
                            "message": "تغییری برای ذخیره نبود",
                            "bot_update_mode": update_mode,
                            "webhook_full_url": (webhook_base + webhook_path) if webhook_base else "",
                        }
                    )
                return RedirectResponse("/settings?tab=bot&saved=1", status_code=303)

            update_env_keys(payload)
            ensure_web_secret()
            get_settings.cache_clear()
            reset_pg()
            from app.services.pg_access import clear_platform_pg_capability_cache

            clear_platform_pg_capability_cache()
            await ask_again_on_new_panel(old_address=current_norm["PG_BASE_URL"], new_address=pg_base)
            pre_boot = BOOT_ID
            schedule_panel_restart(delay_sec=2.5, reason="bot settings saved")
            if ajax:
                return JSONResponse(
                    {
                        "ok": True,
                        "restarting": True,
                        "changed": True,
                        "pre_boot_id": pre_boot,
                        "bot_update_mode": update_mode,
                        "webhook_full_url": (webhook_base + webhook_path) if webhook_base else "",
                        "message": "تنظیمات ذخیره شد — در حال ری‌استارت",
                    }
                )
            return RedirectResponse(
                "/settings?tab=bot&restarting=1",
                status_code=303,
            )

        if tab == "general":
            from app.services.service_control import schedule_panel_restart
            from app.services.setup_wizard import current_setup_values

            current = current_setup_values()
            web_port = str(form.get("WEB_PORT") or "9000").strip()
            public_base = str(form.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
            currency = str(form.get("CURRENCY") or "").strip() or "تومان"
            try:
                from app.services.ssl_certs import https_is_active

                if public_base.startswith("https://") and not https_is_active():
                    public_base = "http://" + public_base[len("https://") :]
            except Exception:
                logger.debug("settings_save: ignored failure", exc_info=True)
            try:
                port_n = int(web_port)
                if port_n < 1 or port_n > 65535:
                    raise ValueError
            except ValueError:
                return RedirectResponse(
                    "/settings?tab=general&err=" + quote("پورت نامعتبر است"),
                    status_code=303,
                )
            if str(port_n) != str(current.get("WEB_PORT") or "9000").strip():
                try:
                    check_web_port(port_n, str(current.get("PG_BASE_URL") or ""),
                                   allow_same_port=form.get("allow_same_port"))
                except PgConnectionError as exc:
                    return RedirectResponse(
                        f"/settings?tab=general&confirm={exc.confirm or ''}&err=" + quote(str(exc)),
                        status_code=303,
                    )
            payload = {
                "WEB_PORT": str(port_n),
                "PUBLIC_BASE_URL": public_base,
                "CURRENCY": currency,
            }
            current_norm = {
                "WEB_PORT": str(current.get("WEB_PORT") or "9000").strip(),
                "PUBLIC_BASE_URL": str(current.get("PUBLIC_BASE_URL") or "").strip().rstrip("/"),
                "CURRENCY": str(current.get("CURRENCY") or "تومان").strip() or "تومان",
            }
            needs_restart = any(
                str(payload.get(k) or "").strip() != str(current_norm.get(k) or "").strip()
                for k in payload
            )
            if not needs_restart:
                return RedirectResponse("/settings?tab=general&saved=1", status_code=303)
            update_env_keys(payload)
            ensure_web_secret()
            get_settings.cache_clear()
            schedule_panel_restart(delay_sec=2.5, reason="panel general settings saved")
            return RedirectResponse(
                "/settings?tab=general&ok=" + quote("تنظیمات ذخیره شد — در حال ری‌استارت"),
                status_code=303,
            )

        if tab == "pwa":
            from app.services.pwa import save_pwa_from_form

            ok, msg = await save_pwa_from_form(session, form)
            if not ok:
                return RedirectResponse(
                    "/settings?tab=pwa&err=" + quote(msg),
                    status_code=303,
                )
            return RedirectResponse(
                "/settings?tab=pwa&saved=1&msg=" + quote(msg),
                status_code=303,
            )

        if tab == "appearance":
            from app.services.bot_appearance import save_appearance_from_form
            from app.services.setup_wizard import current_setup_values

            token = (current_setup_values().get("BOT_TOKEN") or "").strip()
            ok, msg = await save_appearance_from_form(
                session, form, token=token, upload_prefix="main"
            )
            if not ok:
                return RedirectResponse(
                    "/settings?tab=appearance&err=" + quote(msg),
                    status_code=303,
                )
            return RedirectResponse(
                "/settings?tab=appearance&saved=1&msg=" + quote(msg),
                status_code=303,
            )

        if tab == "menu" and form.get("reset_defaults"):
            from app.bot.keyboards import default_menu_layout_settings

            await set_settings_bulk(session, default_menu_layout_settings(for_shop=False))
            return RedirectResponse(
                "/settings?tab=menu&saved=1&msg=" + quote("چیدمان منو به پیش‌فرض برگشت."), status_code=303
            )
        if tab == "menu" or form.get("menu_layout_save"):
            return await _menu_layout_answer(session, form)

        known = keys_for_tab(tab)
        if tab == "menu":
            known = known | {"menu_order"}
        if form.get("reset_defaults") and tab in RESET_QUESTIONS:
            await set_settings_bulk(session, default_values_for_keys(known))
            return RedirectResponse(
                f"/settings?tab={tab}&saved=1&msg=" + quote("متن‌ها و رنگ‌های این بخش به پیش‌فرض برگشت."),
                status_code=303,
            )

        payload: dict[str, str] = {}
        for key in TOGGLE_KEYS:
            if key in known:
                payload[key] = "1" if form.get(f"s_{key}") else "0"
        payload.update(await normalize_plan_scopes(session, {
            key: scope_selection(form.get(f"s_{key}_mode"), form.getlist(f"s_{key}"))
            for key in PLAN_SCOPE_KEYS & known
        }, shop_id=None))
        for key in known:
            if key in TOGGLE_KEYS or key in IMAGE_KEYS or key in PLAN_SCOPE_KEYS:
                continue
            raw = form.get(f"s_{key}")
            if raw is not None and not isinstance(raw, UploadFile):
                val = str(raw)
                if key in SECRET_KEYS and should_keep_secret_value(val):
                    continue
                if key.startswith("btn_style_"):
                    from app.services.button_styles import normalize_style

                    val = normalize_style(val)
                if key == "force_join_channel":
                    from app.services.users import normalize_force_join_channel_value

                    val = normalize_force_join_channel_value(val)
                if key == "connection_guides":
                    val = await serialize_submitted_guides(session, val, reseller_id=None)
                if key == "receipt_dup_policy":
                    from app.services.receipt_fingerprints import normalize_dup_policy

                    val = normalize_dup_policy(val)
                if key.startswith("service_import_"):
                    from app.services.service_import_config import normalize_setting_value

                    val = normalize_setting_value(key, val)
                payload[key] = val
        normalize_threshold_form(payload)
        normalize_service_action_values(payload)
        normalize_rules_form(payload)
        normalize_trial_quota_form(payload)
        if tab == "daily_report":
            from app.services.daily_report import (
                ACTOR_OWNER,
                metrics_for_actor,
                serialize_metric_keys,
            )

            chosen = [
                m.key
                for m in metrics_for_actor(ACTOR_OWNER)
                if form.get(f"m_{m.key}")
            ]
            payload["admin_daily_report_metrics"] = serialize_metric_keys(
                chosen, actor=ACTOR_OWNER
            )
        uploads = DATA_DIR / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        max_image_bytes = 5 * 1024 * 1024
        for key in IMAGE_KEYS:
            if key not in known:
                continue
            if form.get(f"s_{key}_clear"):
                payload[key] = ""
                continue
            upload = form.get(f"s_{key}")
            if isinstance(upload, UploadFile) and upload.filename:
                name = upload.filename.lower()
                ext = Path(name).suffix
                if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                    continue
                dest_name = f"{key}_{uuid.uuid4().hex[:10]}{ext}"
                dest = uploads / dest_name
                content = await upload.read(max_image_bytes + 1)
                if len(content) > max_image_bytes:
                    continue
                if content and matches_image_extension(ext, content):
                    dest.write_bytes(content)
                    payload[key] = f"uploads/{dest_name}"
        safe_tab = quote(tab, safe="")
        backup_error = normalize_backup_payload(payload) if tab == "backup" else None
        if backup_error:
            return RedirectResponse("/settings?tab=backup&err=" + quote(backup_error), status_code=303)
        gateway_error = await payment_tab_error(session, payload, reseller_id=None) if tab == "payment" else None
        if gateway_error:
            back = safe_internal_next(request.query_params.get("next"), "") or "/settings?tab=payment"
            return RedirectResponse(f"{back}{'&' if '?' in back else '?'}err=" + quote(gateway_error), status_code=303)
        if tab == SCREEN_TEXT_TAB:
            try:
                validate_screen_text_settings(payload)
            except ValueError as exc:
                return RedirectResponse(f"/settings?tab={safe_tab}&err=" + quote(str(exc)), status_code=303)
        if payload:
            # Unchanged text keeps the premium emoji it was saved with in the bot.
            existing = await get_all_settings(session)
            try:
                check_changed_texts(existing, payload)
            except ValueError as exc:
                return RedirectResponse(f"/settings?tab={safe_tab}&err=" + quote(str(exc)), status_code=303)
            payload = merge_rich_settings_on_save(existing, payload)
        if payload:
            await set_settings_bulk(session, payload)
            if "connection_guides" in payload:
                await prune_guide_media(session, reseller_id=None)
            removed = await apply_backup_retention(payload) if tab == "backup" else 0
            if removed:
                return RedirectResponse(
                    "/settings?tab=backup&saved=1&msg=" + quote(f"{removed} بکاپ قدیمی‌تر از سرور پاک شد."),
                    status_code=303,
                )
        elif known:
            # Empty payload with expected keys usually means the request body was
            # lost (e.g. CSRF middleware consumed the stream). Do not flash success.
            return RedirectResponse(
                f"/settings?tab={safe_tab}&err="
                + quote("ذخیره انجام نشد — صفحه را تازه کنید و دوباره تلاش کنید."),
                status_code=303,
            )
        next_url = safe_internal_next(request.query_params.get("next"), "")
        if next_url:
            sep = "&" if "?" in next_url else "?"
            return RedirectResponse(f"{next_url}{sep}saved=1", status_code=303)
        return RedirectResponse(f"/settings?tab={safe_tab}&saved=1", status_code=303)
