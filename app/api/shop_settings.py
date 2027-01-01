"""Reseller-facing shop bot settings (web panel subset)."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.api.bot_view import bot_view
from app.api.first_lists import first_lists
from app.bot.keyboards import SHOP_MENU_ORDER
from app.config import DATA_DIR
from app.db.models import ResellerProfile
from app.api.safe_next import safe_internal_next
from app.services.gateway_enable_checks import payment_tab_error
from app.services.image_signatures import matches_image_extension
from app.services.blupal_webhook import webhook_url as blupal_webhook_url
from app.services.setting_defaults import RESET_QUESTIONS
from app.services.variza_webhook import webhook_url as variza_webhook_url
from app.services.resellers import (
    RESELLER_SETTINGS_TABS,
    SHOP_SETTINGS_DOMAIN_POST_TABS,
    SHOP_SETTINGS_DOMAIN_REDIRECTS,
    complete_reseller_setup,
    get_reseller_profile,
)
from app.api.guide_media_pages import SHOP_BASE, guides_media_view
from app.services.authz import shop_feature_allowed
from app.services.bot_link import settings_bot_status, shop_bot_status, shop_token_error
from app.services.card_auto_webhook import webhook_url as card_auto_webhook_url
from app.services.chat_cleanup_config import chat_cleanup_payload
from app.services.entry_approval_config import GROUP_TITLE as ENTRY_APPROVAL_GROUP, PERMISSION as ENTRY_APPROVAL_PERM
from app.services.connection_guides import prune_guide_media, serialize_submitted_guides
from app.services.secret_box import reveal_bot_token
from app.services.main_menu_items import (
    ITEM_LABELS,
    SHOW_SHOP_SETTING,
    TEXT_CHILD_MEANS,
    TEXT_SHOP_HIDDEN_MEANS,
    check_menu_order,
    shop_catalog,
    with_shop_item,
)
from app.services.representative_rights import staff_may_create_children
from app.services.shop_menu_order import CHILD_ITEM, child_flag
from app.services.miniapp_main_app import main_app_guide
from app.services.miniapp_shop import (
    SHOP_SWITCH,
    set_shop_miniapp,
    shop_miniapp_available,
    shop_miniapp_blocker,
    shop_miniapp_url,
    switch_value,
)
from app.services.reseller_bots import schedule_shop_menu_sync
from app.services.settings_button_labels import PLATFORM_ONLY_BTN_KEYS
from app.services.panel_brand import load_own_values
from app.services.settings_tab_groups import (
    area_page_tab,
    group_settings_tabs,
    resolve_merged_tab,
    settings_area,
    tabs_with_page_tabs,
)
from app.services.rich_text import merge_rich_settings_on_save, prepare_settings_values_for_web
from app.services.setting_text_check import check_changed_texts
from app.services.screen_titles import SCREEN_TEXT_TAB, platform_only_screen_text_keys, validate_screen_text_settings
from app.services.alert_thresholds import normalize_threshold_form
from app.services.plan_scope import normalize_plan_scopes, scope_selection
from app.services.service_actions_page import SERVICE_ACTION_TABS, normalize_service_action_values, service_actions_context
from app.services.crypto_rate_rules import normalize_rules_form
from app.services.trial_limits import normalize_trial_quota_form
from app.services.user_errors import domain_error_text
from app.services.users import (
    IMAGE_KEYS,
    PLAN_SCOPE_KEYS,
    PLATFORM_ONLY_SETTING_GROUPS,
    PLATFORM_ONLY_SETTING_KEYS,
    SECRET_KEYS,
    TAB_SETTING_GROUPS,
    TOGGLE_KEYS,
    SETTING_GROUPS,
    default_values_for_keys,
    get_all_settings,
    get_setting,
    keys_for_tab,
    set_settings_bulk,
    should_keep_secret_value,
)
from app.services.outbound_proxy import telegram_session



async def _miniapp_switch_context(session: AsyncSession, profile: ResellerProfile | None) -> dict:
    """The shop's Mini App switch: whether it may be turned on, whether it is, and its address."""
    if profile is None:
        return {"miniapp_available": False, "miniapp_blocker": "", "miniapp_on": False, "miniapp_url": "", "main_app": None}
    on_now = (await get_setting(session, SHOP_SWITCH, "0", reseller_id=int(profile.user_id))) == "1"
    url = shop_miniapp_url(profile.miniapp_key or "")
    return {
        "miniapp_available": await shop_miniapp_available(session, profile),
        "miniapp_blocker": await shop_miniapp_blocker(session, profile),
        "miniapp_on": on_now,
        "miniapp_url": url,
        # The «Open» in search only works while the shop's Mini App itself is on.
        "main_app": await main_app_guide(
            reveal_bot_token(profile.bot_token or ""), url=url, known_username=profile.bot_username
        ) if on_now and url else None,
    }


logger = logging.getLogger(__name__)

def register_shop_settings(app, *, render, require_staff, get_db, require_shop_settings=None):
    allowed_tabs = {t[0] for t in RESELLER_SETTINGS_TABS}
    post_tabs = allowed_tabs | set(SHOP_SETTINGS_DOMAIN_POST_TABS)
    shop_dep = require_shop_settings or require_staff

    def _safe_next(request: Request, fallback: str) -> str:
        return safe_internal_next(request.query_params.get("next"), fallback)

    def _redirect_after_save(request: Request, fallback: str, *, msg: str | None = None) -> RedirectResponse:
        dest = _safe_next(request, fallback)
        sep = "&" if "?" in dest else "?"
        url = f"{dest}{sep}saved=1"
        if msg:
            url += f"&msg={quote(msg)}"
        return RedirectResponse(url, status_code=303)

    def _menu_tab_context(values: dict, catalog: list[str]) -> dict:
        from app.bot.keyboards import DEFAULT_ACTIVE_MENU_ORDER

        order_raw = values.get("menu_order") or ",".join(DEFAULT_ACTIVE_MENU_ORDER)
        order = [p.strip() for p in order_raw.split(",") if p.strip()]
        if "referral" in order and "loyalty" not in order:
            order = ["loyalty" if k == "referral" else k for k in order]
        order = [k for k in order if k != "referral"]
        order = [k for k in order if k in catalog and k != "reseller_apply"]
        order = with_shop_item(order, values.get(SHOW_SHOP_SETTING))
        catalog_meta = {
            "connection_status": {"label": "وضعیت اتصال", "required": False},
            "shop": {"label": "خرید سرویس", "required": False},
            "trial": {"label": "دریافت تست", "required": False},
            "services": {"label": "سرویس‌های من", "required": False},
            "wallet": {"label": "کیف پول", "required": False},
            "support": {"label": "پشتیبانی", "required": False},
            "loyalty": {"label": "باشگاه مشتریان", "required": False},
        }
        if CHILD_ITEM in catalog:
            catalog_meta[CHILD_ITEM] = {"label": ITEM_LABELS[CHILD_ITEM], "required": False}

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
        for key, meta in catalog_meta.items():
            if key not in order:
                pool.append(
                    {
                        "key": key,
                        "label": meta["label"],
                        "required": False,
                    }
                )
        return {"items": items, "pool": pool, "order_csv": ",".join(order), "default_order": [*DEFAULT_ACTIVE_MENU_ORDER, CHILD_ITEM],
                "shop_hidden_means": TEXT_SHOP_HIDDEN_MEANS,
                "child_item_means": TEXT_CHILD_MEANS if CHILD_ITEM in catalog else ""}

    def _rid(staff: dict) -> int | None:
        """Server-side shop tenant only (session → shop_owner_id). Never form/query."""
        from app.services.shop_scope import shop_owner_id

        return shop_owner_id(staff)

    def _is_owner_settings_actor(staff: dict) -> bool:
        """Real Owner (or legacy role=admin chrome) → platform /settings, not shop."""
        from app.services.shop_scope import is_platform_admin

        return bool(is_platform_admin(staff) or staff.get("role") == "admin")

    def _deny_scope() -> RedirectResponse:
        return RedirectResponse(
            "/dashboard?err=" + quote("محدوده فروشگاه مشخص نیست — به داده ادمین اصلی دسترسی ندارید"),
            status_code=303,
        )

    async def _load_profile(session: AsyncSession, user_id: int) -> ResellerProfile | None:
        from sqlalchemy import select

        result = await session.execute(
            select(ResellerProfile).where(ResellerProfile.user_id == user_id)
        )
        return result.scalar_one_or_none()

    @app.get("/shop-settings", response_class=HTMLResponse)
    async def shop_settings_page(
        request: Request,
        staff: dict = Depends(shop_dep),
        session: AsyncSession = Depends(get_db),
    ):
        # Scope from authenticated session only — not role=="reseller" alone.
        if _is_owner_settings_actor(staff):
            return RedirectResponse("/settings", status_code=303)
        rid = _rid(staff)
        if not rid:
            return _deny_scope()

        tab = resolve_merged_tab((request.query_params.get("tab") or "welcome").strip())
        tab, area_key, is_area_list = area_page_tab(tab)
        if tab == "security":
            return RedirectResponse("/security", status_code=303)
        if tab in SHOP_SETTINGS_DOMAIN_REDIRECTS:
            dest = SHOP_SETTINGS_DOMAIN_REDIRECTS[tab]
            from urllib.parse import urlencode

            extra = {}
            for k in ("ok", "err", "saved", "msg"):
                if request.query_params.get(k):
                    extra[k] = request.query_params.get(k)
            if extra:
                sep = "&" if "?" in dest else "?"
                dest = dest + sep + urlencode(extra)
            return RedirectResponse(dest, status_code=303)
        if tab not in allowed_tabs:
            tab = "welcome"

        values = await get_all_settings(session, reseller_id=rid)
        # Texts edited in the bot may be packed with premium emoji; fields show their plain text.
        values = prepare_settings_values_for_web(values)
        if tab == "guides":
            from app.services.connection_guides import (
                default_connection_guides,
                parse_connection_guides,
                serialize_connection_guides,
            )

            if not parse_connection_guides(values.get("connection_guides")):
                values["connection_guides"] = serialize_connection_guides(
                    default_connection_guides()
                )
        values["show_reseller_apply"] = "0"
        if tab == "colors":
            from app.services.payment_destinations import enrich_payment_settings

            values = enrich_payment_settings(values)
        tab_groups = TAB_SETTING_GROUPS.get(tab, [])
        # Hide platform-only fields from reseller menu tab
        groups = {
            name: SETTING_GROUPS[name]
            for name in tab_groups
            if name in SETTING_GROUPS and name not in PLATFORM_ONLY_SETTING_GROUPS
        }
        if tab == "service_import":
            groups.pop("مسیرها و ادمین‌های مجاز", None)
        if tab == "limits" and not shop_feature_allowed(key=ENTRY_APPROVAL_PERM, staff=staff):
            # Nobody in the shop could decide the requests, so the switch is not offered.
            groups.pop(ENTRY_APPROVAL_GROUP, None)
        if tab == "menu":
            for name, fields in list(groups.items()):
                groups[name] = [f for f in fields if f[0] != "show_reseller_apply"]
        if tab == "buttons":
            # Shop bots don't need platform-admin / apply button labels
            groups = {
                name: kept for name, fields in groups.items() if (kept := [f for f in fields if f[0] not in PLATFORM_ONLY_BTN_KEYS])
            }
        if tab == SCREEN_TEXT_TAB:
            # A shop edits its customer and reseller menus only.
            hidden = platform_only_screen_text_keys()
            groups = {name: kept for name, fields in groups.items() if (kept := [f for f in fields if f[0] not in hidden])}

        profile = await _load_profile(session, rid)
        ctx: dict = {
            "staff": staff,
            "blupal_webhook_url": blupal_webhook_url(rid) if tab == "payment" else "",
            "card_auto_webhook_url": card_auto_webhook_url(rid) if tab == "payment" else "",
            "variza_webhook_url": variza_webhook_url(rid) if tab == "payment" else "",
            "values": values,
            "groups": groups,
            "tab_groups": list(groups.keys()),
            "tabs": RESELLER_SETTINGS_TABS,
            "tab_nav": group_settings_tabs(tabs_with_page_tabs(RESELLER_SETTINGS_TABS, staff), tab, area=area_key),
            "tab": tab,
            "settings_area": settings_area(area_key, base="/shop-settings", bot_title="تنظیمات فروشگاه"),
            "is_area_list": is_area_list,
            "saved": request.query_params.get("saved") == "1",
            "saved_msg": request.query_params.get("msg") or "",
            "shop_mode": True,
            "settings_base": "/shop-settings",
            "reset_question": RESET_QUESTIONS.get(tab, ""),
            "profile": profile,
        }
        # Single flash above page title (base.html)
        if request.query_params.get("saved") == "1":
            ctx["flash_ok"] = request.query_params.get("msg") or "ذخیره شد."
        if request.query_params.get("err"):
            ctx["flash_err"] = request.query_params.get("err")

        ctx.update(await first_lists(session, staff, tab))
        if tab in {"menu", "welcome"}:
            ctx["bot_view"] = bot_view(values, for_shop=True, with_child=staff_may_create_children(staff))
        if tab == "menu":
            ctx.update(_menu_tab_context(values, await shop_catalog(session, rid, SHOP_MENU_ORDER)))
        elif tab in {"terms", "limits", "guides"}:
            from app.services.button_styles import STYLE_OPTIONS

            ctx["style_options"] = STYLE_OPTIONS
        elif tab == "colors":
            from app.services.button_styles import STYLE_OPTIONS, colors_page_grouped_sections

            ctx["colors_page_sections"] = colors_page_grouped_sections(for_reseller=True)
            ctx["style_options"] = STYLE_OPTIONS
        elif tab == "bot":
            token = (reveal_bot_token(profile.bot_token) if profile else "") or ""
            ctx["bot_status"] = shop_bot_status(await settings_bot_status(token))
            ctx["bot_token_masked"] = ("••••" + token[-6:]) if len(token) > 8 else ("••••" if token else "")
            ctx["bot_username"] = (profile.bot_username if profile else "") or ""
        elif tab == "brand":
            ctx["brand_values"] = await load_own_values(session, rid)
            ctx["brand_form_action"] = "/panel-brand"
        elif tab == "miniapp":
            ctx.update(await _miniapp_switch_context(session, profile))
        elif tab == "links":
            from app.services.quick_links import build_magic_links_context

            ctx.update(await build_magic_links_context(session, staff))
        elif tab == "appearance":
            from app.services.bot_appearance import load_appearance_context

            token = (reveal_bot_token(profile.bot_token) if profile else "") or ""
            uname = (profile.bot_username if profile else "") or ""
            ctx["bot_username"] = uname
            ctx.update(
                await load_appearance_context(
                    session,
                    token=token,
                    reseller_id=rid,
                    fallback_username=uname,
                )
            )
        elif tab == "notifications":
            from app.services.authz import resolve_shop_permissions_from_profile
            from app.services.notifications import (
                get_shop_notify_prefs,
                shop_notify_catalog,
            )

            perms = list(staff.get("permissions") or []) or list(
                resolve_shop_permissions_from_profile(profile) or []
            )
            ctx["notify_items"] = shop_notify_catalog(perms)
            ctx["notify_prefs"] = await get_shop_notify_prefs(session, rid)
        elif tab in SERVICE_ACTION_TABS:
            ctx.update(await service_actions_context(session, rid))
        elif tab == "daily_report":
            from app.services.daily_report import (
                ACTOR_SHOP,
                DEFAULT_REPORT_TEMPLATE,
                metric_groups_for_ui,
                parse_metric_keys,
            )

            actor = ACTOR_SHOP
            ctx["daily_report_actor"] = actor
            ctx["daily_report_metric_groups"] = metric_groups_for_ui(actor)
            ctx["daily_report_enabled_metrics"] = parse_metric_keys(
                values.get("admin_daily_report_metrics"), actor=actor
            )
            if not (values.get("admin_daily_report_template") or "").strip():
                values["admin_daily_report_template"] = DEFAULT_REPORT_TEMPLATE
        elif tab == "guides":
            ctx["guides_media"] = await guides_media_view(session, SHOP_BASE, reseller_id=rid)
            ctx["guides_media_base"] = SHOP_BASE

        return render(request, "shop_settings.html", ctx)

    @app.post("/shop-settings")
    async def shop_settings_save(
        request: Request,
        staff: dict = Depends(shop_dep),
        session: AsyncSession = Depends(get_db),
    ):
        if _is_owner_settings_actor(staff):
            return RedirectResponse("/settings", status_code=303)
        rid = _rid(staff)
        if not rid:
            return _deny_scope()
        tab = (request.query_params.get("tab") or "welcome").strip()
        if tab not in post_tabs:
            return RedirectResponse("/shop-settings", status_code=303)

        form = await request.form()
        # Ignore any client-supplied reseller_id — authority is session scope only.
        profile = await _load_profile(session, rid)
        if not profile:
            return RedirectResponse("/logout", status_code=303)

        if tab == "bot":
            token = str(form.get("BOT_TOKEN") or "").strip()
            if not token:
                return RedirectResponse(
                    "/shop-settings?tab=bot&err=" + quote("توکن ربات الزامی است"),
                    status_code=303,
                )
            try:
                from aiogram import Bot

                bot = Bot(token=token, session=telegram_session())
                try:
                    me = await bot.get_me()
                    uname = me.username or str(me.id)
                    tg_id = int(me.id)
                finally:
                    await bot.session.close()
                await complete_reseller_setup(
                    session,
                    profile,
                    bot_token=token,
                    bot_username=uname,
                    bot_telegram_id=tg_id,
                    bot_only=True,
                )
                from app.services.reseller_bots import start_reseller_bot_for_profile

                await start_reseller_bot_for_profile(profile.id)
            except ValueError as e:
                return RedirectResponse(
                    "/shop-settings?tab=bot&err=" + quote(str(e)),
                    status_code=303,
                )
            except Exception as exc:
                logging.getLogger(__name__).warning("shop bot token was not saved: %s", type(exc).__name__)
                return RedirectResponse(
                    "/shop-settings?tab=bot&err=" + quote(shop_token_error(exc)),
                    status_code=303,
                )
            return RedirectResponse("/shop-settings?tab=bot&saved=1", status_code=303)

        if tab == "appearance":
            from app.services.bot_appearance import save_appearance_from_form

            token = (reveal_bot_token(profile.bot_token) or "").strip()
            if not token:
                return RedirectResponse(
                    "/shop-settings?tab=appearance&err="
                    + quote("ابتدا توکن ربات اختصاصی را در تب «ربات اختصاصی» ذخیره کنید"),
                    status_code=303,
                )
            ok, msg = await save_appearance_from_form(
                session,
                form,
                token=token,
                reseller_id=rid,
                upload_prefix=f"r{rid}",
            )
            if not ok:
                return RedirectResponse(
                    "/shop-settings?tab=appearance&err=" + quote(msg),
                    status_code=303,
                )
            # The shop bot's «Open» button follows its own Mini App, never the platform's.
            schedule_shop_menu_sync([int(profile.id)])
            return RedirectResponse(
                "/shop-settings?tab=appearance&saved=1&msg=" + quote(msg),
                status_code=303,
            )

        from app.services.service_import_config import PLATFORM_ONLY_KEYS

        # Subscription paths and extra panel admins describe the one panel: Owner only.
        known = keys_for_tab(tab) - PLATFORM_ONLY_KEYS - PLATFORM_ONLY_BTN_KEYS - PLATFORM_ONLY_SETTING_KEYS
        if tab == "menu":
            known = known | {"menu_order"}
            known.discard("show_reseller_apply")
        if tab == "colors":
            # ACL: shop may only persist reseller-allowed btn_style_* (no admin leak).
            from app.services.button_styles import allowed_style_setting_keys

            known = known & allowed_style_setting_keys(for_reseller=True)
        known -= platform_only_screen_text_keys()
        if tab == "menu" and form.get("reset_defaults"):
            from app.bot.keyboards import default_menu_layout_settings

            await set_settings_bulk(session, default_menu_layout_settings(for_shop=True), reseller_id=rid)
            return _redirect_after_save(request, "/shop-settings?tab=menu", msg="چیدمان منو به پیش‌فرض برگشت.")
        if form.get("reset_defaults") and tab in RESET_QUESTIONS:
            await set_settings_bulk(session, default_values_for_keys(known), reseller_id=rid)
            return _redirect_after_save(
                request, f"/shop-settings?tab={tab}", msg="متن‌ها و رنگ‌های این بخش به پیش‌فرض برگشت."
            )

        payload: dict[str, str] = {}
        for key in TOGGLE_KEYS:
            if key in known:
                payload[key] = "1" if form.get(f"s_{key}") else "0"
        payload.update(await normalize_plan_scopes(session, {
            key: scope_selection(form.get(f"s_{key}_mode"), form.getlist(f"s_{key}"))
            for key in PLAN_SCOPE_KEYS & known
        }, shop_id=rid))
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
                    val = await serialize_submitted_guides(session, val, reseller_id=rid)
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
                ACTOR_SHOP,
                metrics_for_actor,
                serialize_metric_keys,
            )

            chosen = [
                m.key
                for m in metrics_for_actor(ACTOR_SHOP)
                if form.get(f"m_{m.key}")
            ]
            payload["admin_daily_report_metrics"] = serialize_metric_keys(
                chosen, actor=ACTOR_SHOP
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
                dest_name = f"r{rid}_{key}_{uuid.uuid4().hex[:10]}{ext}"
                dest = uploads / dest_name
                content = await upload.read(max_image_bytes + 1)
                if len(content) > max_image_bytes:
                    continue
                if content and matches_image_extension(ext, content):
                    dest.write_bytes(content)
                    payload[key] = f"uploads/{dest_name}"

        # Always keep apply button off on reseller shops
        payload["show_reseller_apply"] = "0"
        # Never allow notify_* smuggling into ResellerSetting via generic settings save
        # (shop notify prefs go through /shop-notifications with an ACL allowlist).
        for k in list(payload.keys()):
            if str(k).startswith("notify_"):
                payload.pop(k, None)
        # Never allow admin-only btn_style_* smuggling into ResellerSetting.
        from app.services.button_styles import allowed_style_setting_keys

        allowed_btn = allowed_style_setting_keys(for_reseller=True)
        for k in list(payload.keys()):
            if str(k).startswith("btn_style_") and k not in allowed_btn:
                payload.pop(k, None)
        gateway_error = await payment_tab_error(session, payload, reseller_id=rid) if tab == "payment" else None
        if gateway_error:
            back = _safe_next(request, "/shop-settings?tab=payment")
            return RedirectResponse(f"{back}{'&' if '?' in back else '?'}err=" + quote(gateway_error), status_code=303)
        if tab == SCREEN_TEXT_TAB:
            try:
                validate_screen_text_settings(payload)
            except ValueError as exc:
                return RedirectResponse(f"/shop-settings?tab={tab}&err=" + quote(str(exc)), status_code=303)
        # Unchanged text keeps the premium emoji it was saved with in the bot.
        existing = await get_all_settings(session, reseller_id=rid)
        try:
            check_changed_texts(existing, payload)
        except ValueError as exc:
            return RedirectResponse(f"/shop-settings?tab={tab}&err=" + quote(str(exc)), status_code=303)
        payload = merge_rich_settings_on_save(existing, payload)
        await set_settings_bulk(session, payload, reseller_id=rid)
        if "connection_guides" in payload:
            await prune_guide_media(session, reseller_id=rid)
        return _redirect_after_save(request, f"/shop-settings?tab={tab}")

    @app.post("/shop-notifications")
    async def shop_notifications_save(
        request: Request,
        staff: dict = Depends(shop_dep),
        session: AsyncSession = Depends(get_db),
    ):
        """Save shop Telegram notify prefs — ResellerSetting only, ACL-filtered."""
        if _is_owner_settings_actor(staff):
            return RedirectResponse("/settings", status_code=303)
        rid = _rid(staff)
        if not rid:
            return _deny_scope()
        profile = await _load_profile(session, rid)
        if not profile:
            return RedirectResponse("/logout", status_code=303)

        from app.services.authz import resolve_shop_permissions_from_profile
        from app.services.notifications import (
            PLATFORM_ONLY_NOTIFY_KEYS,
            save_shop_notify_prefs,
            shop_notify_allowed_keys,
        )

        perms = list(staff.get("permissions") or []) or list(
            resolve_shop_permissions_from_profile(profile) or []
        )
        allowed = shop_notify_allowed_keys(perms)
        # Belt-and-suspenders: never accept platform-only keys from the form
        allowed -= set(PLATFORM_ONLY_NOTIFY_KEYS)

        form = await request.form()
        await save_shop_notify_prefs(
            session,
            rid,
            dict(form),
            allowed_keys=allowed,
        )
        return RedirectResponse(
            "/shop-settings?tab=notifications&saved=1&msg="
            + quote("نوتیفیکیشن‌های فروشگاه ذخیره شد"),
            status_code=303,
        )

    @app.post("/shop-settings/miniapp")
    async def shop_miniapp_save(
        request: Request,
        staff: dict = Depends(shop_dep),
        session: AsyncSession = Depends(get_db),
    ):
        """The shop owner turns the shop's Mini App on or off; the shop comes from the session."""
        if _is_owner_settings_actor(staff):
            return RedirectResponse("/settings", status_code=303)
        rid = _rid(staff)
        profile = await get_reseller_profile(session, rid) if rid else None
        if profile is None:
            return _deny_scope()
        form = await request.form()
        try:
            await set_shop_miniapp(session, profile, enabled=switch_value(form, SHOP_SWITCH) == "1")
        except ValueError as exc:
            return RedirectResponse(f"/shop-settings?tab=miniapp&err={quote(str(exc))}", status_code=303)
        schedule_shop_menu_sync([int(profile.id)])
        return RedirectResponse("/shop-settings?tab=miniapp&saved=1", status_code=303)

    @app.post("/shop-settings/menu-layout")
    async def shop_menu_layout_save(
        request: Request,
        staff: dict = Depends(shop_dep),
        session: AsyncSession = Depends(get_db),
    ):
        if _is_owner_settings_actor(staff):
            return RedirectResponse("/settings", status_code=303)
        rid = _rid(staff)
        if not rid:
            return _deny_scope()
        form = await request.form()
        order = [p.strip() for p in str(form.get("menu_order") or "").split(",") if p.strip()]
        catalog = await shop_catalog(session, rid, SHOP_MENU_ORDER)
        order = [k for k in order if k in catalog and k not in {"reseller_apply", "miniapp"}]
        try:
            check_menu_order(order)
        except ValueError as exc:
            return RedirectResponse("/shop-settings?tab=menu&err=" + quote(domain_error_text(exc)), status_code=303)
        layout = str(form.get("menu_layout") or "compact").strip()
        from app.bot.keyboards import sync_show_flags_for_order
        from app.services.users import set_settings_bulk

        payload = {"menu_order": ",".join(order), **sync_show_flags_for_order(order), **child_flag(order, catalog)}
        payload["show_reseller_apply"] = "0"
        payload["show_miniapp"] = "0"
        payload.update(chat_cleanup_payload(form))
        if layout in {"classic", "compact"}:
            payload["menu_layout"] = layout
        await set_settings_bulk(session, payload, reseller_id=rid)
        return RedirectResponse("/shop-settings?tab=menu&saved=1", status_code=303)

    @app.post("/shop-supports/save")
    async def shop_supports_save(
        request: Request,
        staff: dict = Depends(shop_dep),
        session: AsyncSession = Depends(get_db),
    ):
        if _is_owner_settings_actor(staff):
            return RedirectResponse("/tickets?supports=1&stab=contacts", status_code=303)
        from app.services.support_contacts import contacts_from_form_json, save_submitted_support_contacts

        rid = _rid(staff)
        if not rid:
            return _deny_scope()
        form = await request.form()
        raw = form.get("support_contacts")
        if raw is not None:
            contacts, err = contacts_from_form_json(str(raw))
            if err:
                return RedirectResponse(
                    f"/tickets?supports=1&stab=contacts&err={quote(err)}",
                    status_code=303,
                )
            await save_submitted_support_contacts(session, contacts or [], reseller_id=rid)
            return RedirectResponse("/tickets?supports=1&stab=contacts&saved=1", status_code=303)

        from app.services.button_styles import parse_item_button_style_form
        from app.services.support_contacts import upsert_support_contact

        contact_id = str(form.get("id") or "").strip() or None
        title = str(form.get("title") or "").strip()
        telegram = str(form.get("telegram") or "").strip()
        try:
            sort = int(str(form.get("sort") or "0").strip() or "0")
        except ValueError:
            sort = 0
        enabled = str(form.get("enabled") or "") in {"1", "on", "true", "yes"}
        if contact_id and "enabled" not in form:
            enabled = False
        button_style = parse_item_button_style_form(form)
        _, err = await upsert_support_contact(
            session,
            contact_id=contact_id,
            title=title,
            telegram=telegram,
            sort=sort,
            enabled=enabled,
            button_style=button_style,
            reseller_id=rid,
        )
        if err:
            return RedirectResponse(
                f"/tickets?supports=1&stab=contacts&err={quote(err)}",
                status_code=303,
            )
        return RedirectResponse("/tickets?supports=1&stab=contacts&saved=1", status_code=303)

    @app.post("/shop-supports/delete")
    async def shop_supports_delete(
        request: Request,
        staff: dict = Depends(shop_dep),
        session: AsyncSession = Depends(get_db),
    ):
        if _is_owner_settings_actor(staff):
            return RedirectResponse("/tickets?supports=1&stab=contacts", status_code=303)
        from app.services.support_contacts import delete_support_contact

        rid = _rid(staff)
        if not rid:
            return _deny_scope()
        form = await request.form()
        contact_id = str(form.get("id") or "").strip()
        if contact_id:
            await delete_support_contact(session, contact_id, reseller_id=rid)
        return RedirectResponse("/tickets?supports=1&stab=contacts&saved=1", status_code=303)
