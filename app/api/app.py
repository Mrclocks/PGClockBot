from __future__ import annotations

import logging
import time
from functools import partial
from pathlib import Path
from typing import Any, NoReturn, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, BadTimeSignature, URLSafeTimedSerializer
from jinja2 import pass_context
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.account_hold_pages import register_account_hold_pages
from app.api.account_security_pages import register_account_security_pages
from app.api.assistant_chat_pages import register_assistant_chat_pages
from app.api.assistant_pages import register_assistant_pages
from app.api.billing_report_pages import register_billing_report_pages
from app.api.bot_overview_pages import register_bot_overview_pages
from app.api.campaign_optout_pages import register_campaign_optout_pages
from app.api.cashback_pages import register_cashback_pages
from app.api.catalog_discounts import register_catalog_discounts
from app.api.category_sales_pages import register_category_sales_pages
from app.api.cleanup_settings_pages import register_cleanup_settings_pages
from app.api.connection_status_pages import register_connection_status_pages
from app.api.custom_plan_pages import register_custom_plan_pages
from app.api.dashboard_trend_pages import register_dashboard_trend_pages
from app.api.discount_rule_pages import register_discount_rule_pages
from app.api.emergency_pages import register_emergency_pages
from app.api.entry_approval_pages import register_entry_approval_pages
from app.api.error_pages import ErrorAudience, render_customer_error, request_error_audience
from app.api.fastapi_telemetry import telemetry_options
from app.api.finance_export_pages import register_finance_export_pages
from app.api.funnel_pages import register_funnel_pages
from app.api.gift_code_pages import register_gift_code_pages
from app.api.guide_media_pages import register_guide_media_pages
from app.api.home_pages import register_home_pages
from app.api.login_brand import register_login_brand
from app.api.login_guard import client_ip as _client_ip
from app.api.maintenance_pages import register_maintenance_pages
from app.api.marketing_pages import register_marketing_pages
from app.api.nav_pages import nav_for_request, register_nav_pages
from app.api.home_shortcuts import register_home_shortcuts
from app.api.mobile_bar_settings import register_mobile_bar_settings
from app.api.notify_bot_pages import register_notify_bot_pages
from app.api.order_purge_pages import register_order_purge_pages
from app.api.order_review_pages import register_order_review_pages
from app.api.panel_brand_pages import register_panel_brand_pages
from app.api.keep_place import KeepPlaceMiddleware
from app.api.panel_connection import PanelConnectionMiddleware, finish_panel_authentication
from app.api.panel_search_pages import register_panel_search_pages
from app.api.payg_charge_pages import register_payg_charge_pages
from app.api.pg_extra_pages import register_pg_extra_pages
from app.api.pg_no_access import PgPagesUnavailable, live_pg_home, register_pg_no_access
from app.api.pg_pages import register_pg_pages
from app.api.pg_panel_access_pages import register_pg_panel_access_pages
from app.api.plan_pages import register_plan_pages
from app.api.proxy_pages import register_proxy_pages
from app.api.random_discounts import register_random_discounts
from app.api.referral_gift_pages import register_referral_gift_pages
from app.api.representative_role_pages import register_representative_role_pages
from app.api.reseller_finance_pages import register_reseller_finance_pages
from app.api.reservation_pages import register_reservation_pages
from app.api.restore_gate_middleware import register_restore_gate
from app.api.restore_review_pages import register_restore_review_pages
from app.api.service_cleanup_pages import register_service_cleanup_pages
from app.api.service_hold_pages import register_service_hold_pages
from app.api.service_import_assign_pages import register_service_import_assign_pages
from app.api.service_import_pages import register_service_import_pages
from app.api.setup_pages import register_setup_pages
from app.api.setup_migration_pages import is_migration_sender, register_setup_migration_pages
from app.api.setup_restore_pages import register_setup_restore_pages
from app.api.shop_credit_pages import register_shop_credit_pages
from app.api.owner_package_pages import register_owner_package_pages
from app.api.package_change_pages import register_package_change_pages
from app.api.payg_usage_pages import register_payg_usage_pages
from app.api.shop_payg_price_pages import register_shop_payg_price_pages
from app.api.shop_customer_block_pages import register_shop_customer_block_pages
from app.api.shop_points_pages import register_shop_points_pages
from app.api.shop_wallet_pages import register_shop_wallet_pages
from app.api.staff_audit_pages import register_staff_audit_pages
from app.api.static_files import GuideStatic, PanelStatic
from app.api.child_package_pages import register_child_package_pages
from app.api.child_request_pages import register_child_request_pages
from app.api.sub_representative_pages import register_sub_representative_pages
from app.api.support_settings_pages import register_support_settings_pages
from app.api.ticket_canned_pages import register_ticket_canned_pages
from app.api.tools_pages import register_tools_pages
from app.api.trial_reset_pages import register_trial_reset_pages
from app.api.trial_users_pages import register_trial_users_pages
from app.api.old_link_pages import register_old_link_routes
from app.api.old_links_settings_pages import register_old_links_settings
from app.api.update_routes import register_update_routes
from app.api.user_list_pages import register_user_list_pages
from app.api.web_login import LoginFinisher, register_login_step_pages
from app.config import DATA_DIR, get_settings
from app.db.session import SessionLocal
from app.services.nav_work_counts import NO_WORK
from app.services.panel_sidebar_counts import attach_sidebar_counts
from app.services.bot_admins import (
    BOT_ADMIN_SETTINGS_HREF,
    is_bot_admin,
    role_badge,
)
from app.services.button_styles import STYLE_OPTIONS
from app.services.crypto_rate_rules import web_view as crypto_rate_web_view
from app.services.csp_nonce import ScriptNonceExtension, set_request_nonce
from app.services.guide_links import guide_topic_id
from app.services.marketing_nav import marketing_tabs
from app.services.message_buttons import target_groups as message_button_target_groups
from app.services.message_variables import template_variable_specs, variable_samples
from app.services.rich_text import HTML_TEXT_KEYS
from app.services.miniapp_branding import ACCENT_PRESETS
from app.services.assistant_settings import button_visible as assistant_button_visible
from app.services.mobile_bar import DEFAULT_LOOK, load_bar_look
from app.services.notifications import SYSTEM_NOTIFY_KEYS
from app.services.panel_assets import asset_version, get_panel_asset_cache_key
from app.services.panel_brand import (
    BRAND_PRESET_CSS,
    DEFAULT_BRAND,
    DEFAULT_COLOR_HEX,
    DEFAULT_COLOR_LABEL,
    brand_for_staff,
)
from app.services.panel_brand import PRESETS as BRAND_PRESETS
from app.services.panel_nav import DOT_LABELS as NAV_DOT_LABELS
from app.services.panel_nav import build_dock, sidebar_for_template
from app.services.pg_panel_access import apply_pg_panel_access, is_pg_panel_blocked
from app.services.platform_identity import is_explicit_owner_staff
from app.services.psp_gateways import psp_gateways_form_json
from app.services.representative_rights import attach_family_rights
from app.services.resellers import (
    feature_perm_groups,
)
from app.services.resource_cost import CONNECTION_MONITOR_COST, HEAVY_LABEL, HEAVY_SETTINGS
from app.services.security_policy import (
    PUBLIC_FORM_MAX_BODY_BYTES,
    content_length_ok,
    request_host_allowed,
)
from app.services.settings_hub import (
    hub_sections,
    settings_place,
    system_hub_sections,
    system_settings_groups,
)
from app.services.settings_tab_groups import (
    settings_area,
    settings_area_of,
)
from app.services.setup_wizard import (
    ensure_setup_gate_token,
    ensure_web_secret,
    is_local_setup_client,
    is_setup_complete,
    normalize_webhook_base_url,
    normalize_webhook_path,
    rotate_setup_gate_token,
    setup_gate_cookie_max_age,
    setup_gate_ok,
)
from app.services.setting_defaults import text_default
from app.services.shop_scope import is_platform_admin
from app.services.shop_ended import SHOP_ENDED_WEB, shop_has_ended
from app.services.tools_nav import tool_sections
from app.services.updates import local_version
from app.services.user_card import can_open_user_card
from app.services.users import (
    SETTING_RISK_NOTES,
    SETTING_VISIBILITY,
)
from app.services.web_auth import (
    admin_session_version,
    load_web_admin,
)
from app.services.web_sessions import session_counts

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
templates.env.add_extension(ScriptNonceExtension)

from app.services.date_display import browser_calendar
from app.services.formatting import node_status_fa, order_status_fa, pg_user_status_fa, ticket_status_fa
from app.services.web_numbers import WEB_NUMBER_FILTERS

templates.env.filters.update(WEB_NUMBER_FILTERS)
templates.env.filters["order_status"] = order_status_fa
templates.env.filters["ticket_status"] = ticket_status_fa
templates.env.filters["node_status"] = node_status_fa
templates.env.filters["pg_user_status"] = pg_user_status_fa
templates.env.globals["app_version"] = local_version()
templates.env.globals["date_calendar"] = browser_calendar
templates.env.globals["psp_gateways_form_json"] = psp_gateways_form_json
templates.env.globals["crypto_rate_view"] = crypto_rate_web_view
templates.env.globals["miniapp_accent_presets"] = ACCENT_PRESETS
templates.env.globals["setting_text_default"] = text_default
templates.env.globals["setting_visibility"] = SETTING_VISIBILITY
templates.env.globals["setting_risk_notes"] = SETTING_RISK_NOTES
# Switches whose background work is heavy carry a «پر مصرف» tag (DESIGN_SYSTEM.md §6, heavy switch).
templates.env.globals["setting_heavy_notes"] = HEAVY_SETTINGS
templates.env.globals["heavy_label"] = HEAVY_LABEL
templates.env.globals["connection_monitor_cost"] = CONNECTION_MONITOR_COST
templates.env.globals["brand_presets"] = BRAND_PRESETS
# The direct-message modal sits on many pages: its button targets and colours come from one place.
templates.env.globals["message_button_dm_groups"] = message_button_target_groups(links=True, plans=False, renew=True)
templates.env.globals["message_button_styles"] = STYLE_OPTIONS
templates.env.globals["system_notify_keys"] = SYSTEM_NOTIFY_KEYS
# Role badges and role forms follow ADMIN_IDS, the list the bot reads, not the stored role.
templates.env.globals["role_badge"] = role_badge
templates.env.globals["is_bot_admin"] = is_bot_admin
templates.env.globals["bot_admin_settings_href"] = BOT_ADMIN_SETTINGS_HREF
# Settings areas open on a list and show their place on detail pages (DESIGN_SYSTEM.md §6-2).
templates.env.globals["hub_sections"] = hub_sections
# The area of a settings page rendered without one in its context (its tab decides it).
templates.env.globals["settings_area_for"] = lambda tab, base, title: settings_area(
    settings_area_of(tab), base=base, bot_title=title
)
templates.env.globals["settings_place"] = settings_place
templates.env.globals["system_settings_groups"] = system_settings_groups
templates.env.globals["system_hub_sections"] = system_hub_sections
templates.env.globals["marketing_tabs"] = marketing_tabs
# Request context overrides these; they keep templates that render without a signed-in person working.
templates.env.globals["panel_brand"] = DEFAULT_BRAND
templates.env.globals["panel_brand_css"] = BRAND_PRESET_CSS
templates.env.globals["default_brand_color_hex"] = DEFAULT_COLOR_HEX
templates.env.globals["default_brand_color_label"] = DEFAULT_COLOR_LABEL
templates.env.globals["panel_script_cache_key"] = get_panel_asset_cache_key("panel.js")
templates.env.globals["asset_v"] = partial(asset_version, fallback=local_version())
templates.env.globals["panel_widget_cache_key"] = get_panel_asset_cache_key("panel_widget_request.js")
templates.env.globals["panel_ok_flash_cache_key"] = get_panel_asset_cache_key("panel_ok_flash.js")
templates.env.globals["money_inputs_cache_key"] = get_panel_asset_cache_key("money-inputs.js")
templates.env.globals["list_inputs_cache_key"] = get_panel_asset_cache_key("list-inputs.js")
templates.env.globals["sales_chart_cache_key"] = get_panel_asset_cache_key("sales-chart.js")
try:
    from app.services.update_channel import badge_context as _badge_context_boot

    _badge_boot = _badge_context_boot()
    templates.env.globals["deployed_channel"] = _badge_boot["deployed_channel"]
    templates.env.globals["deployed_channel_label"] = _badge_boot["deployed_channel_label"]
except Exception:
    templates.env.globals["deployed_channel"] = "main"
    templates.env.globals["deployed_channel_label"] = "پایدار"
templates.env.globals["order_status_fa"] = order_status_fa


@pass_context
def _panel_sidebar(
    context: Any, staff: Any, identity: Any, is_owner: bool, marketing_sections: Any, path: str, tab: str
) -> Any:
    # base.html passes the same six arguments as earlier releases and the tools menu comes from the page
    # context: an update writes the new templates before the panel restarts, and the old process must
    # still be able to render them.
    return sidebar_for_template(
        staff, identity, is_owner, marketing_sections, path, tab, tool_sections=context.get("tool_sections") or ()
    )


templates.env.globals["panel_sidebar"] = _panel_sidebar
templates.env.globals["panel_dock"] = build_dock
templates.env.globals["nav_dot_labels"] = NAV_DOT_LABELS
templates.env.globals["feature_perm_groups"] = feature_perm_groups
templates.env.globals["can_open_user_card"] = can_open_user_card
templates.env.globals["ticket_status_fa"] = ticket_status_fa
templates.env.globals["template_variable_specs"] = template_variable_specs
templates.env.globals["variable_samples"] = variable_samples()
templates.env.globals["html_text_keys"] = HTML_TEXT_KEYS


def render_panel_status(
    request: Request,
    *,
    code: int | str,
    title: str,
    message: str,
    ref: str | None = None,
    primary_href: str | None = "/home",
    primary_label: str = "صفحهٔ اول",
    secondary_href: str | None = "/logout",
    secondary_label: str = "خروج",
    guide_heading: str | None = None,
    guide_steps: list[dict] | None = None,
    code_block: str | None = None,
    guide_note: str | None = None,
    footer: str | None = None,
    http_status: int | None = None,
    watermark: str | None = None,
    kicker: str | None = None,
    body_html: str = "",
    show_close_button: bool = False,
    close_button_label: str = "بستن",
):
    """Shared branded status page (404 / 403 / 500 / setup gate / payment returns)."""
    from app.api.status_render import render_status_page

    return render_status_page(
        request,
        kind=code,
        title=title,
        message=message,
        http_status=http_status,
        watermark=watermark,
        kicker=kicker,
        ref=ref,
        primary_href=primary_href,
        primary_label=primary_label,
        secondary_href=secondary_href,
        secondary_label=secondary_label,
        guide_heading=guide_heading,
        guide_steps=guide_steps,
        code_block=code_block,
        guide_note=guide_note,
        body_html=body_html,
        footer=footer,
        show_close_button=show_close_button,
        close_button_label=close_button_label,
    )


def _load_guide_topics() -> dict:
    """Populate Jinja globals so macros see help topics without ``with context``."""
    try:
        from app.services.guide_catalog import panel_help_payload

        panel_help_payload.cache_clear()
        return panel_help_payload()
    except Exception:
        return {}


templates.env.globals["guide_topics"] = _load_guide_topics()


class NotAuthenticated(Exception):
    def __init__(self, message: str | None = None, *, login_error: str | None = None):
        self.message = message
        self.login_error = login_error or message
        super().__init__(message or "not authenticated")


class NotAdmin(Exception):
    """Raised when staff lacks a permission.

    Optional ``redirect`` uses *live* ACL (not the session cookie) so role
    downgrades cannot infinite-redirect via stale ``pg_permissions``.
    """

    def __init__(self, redirect: str | None = None):
        self.redirect = redirect


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = dict(context or {})
    ctx.setdefault("flash_ok", None)
    ctx.setdefault("flash_err", None)
    ctx.setdefault("open_edit", None)
    ctx.setdefault("app_version", local_version())
    if "deployed_channel" not in ctx or "deployed_channel_label" not in ctx:
        try:
            from app.services.update_channel import badge_context

            badge = badge_context()
            ctx.setdefault("deployed_channel", badge["deployed_channel"])
            ctx.setdefault("deployed_channel_label", badge["deployed_channel_label"])
        except Exception:
            ctx.setdefault("deployed_channel", "main")
            ctx.setdefault("deployed_channel_label", "پایدار")
    try:
        from app.services.csrf import ensure_csrf_token

        ctx.setdefault("csrf_token", ensure_csrf_token(request))
    except Exception:
        ctx.setdefault("csrf_token", "")
    nonce = getattr(request.state, "csp_nonce", None)
    if not nonce:
        import secrets as _secrets

        nonce = _secrets.token_urlsafe(16)
        request.state.csp_nonce = nonce
    ctx.setdefault("csp_nonce", nonce)
    ctx.setdefault("panel_brand", getattr(request.state, "panel_brand", None) or DEFAULT_BRAND)
    ctx.setdefault("panel_brand_css", BRAND_PRESET_CSS)
    ctx.setdefault("bar_look", getattr(request.state, "bar_look", DEFAULT_LOOK))
    ctx.setdefault("assistant_button", getattr(request.state, "assistant_button", False))
    if "pwa_name" not in ctx:
        try:
            from app.services.pwa import panel_display_name

            ctx["pwa_name"] = panel_display_name()
        except Exception:
            ctx["pwa_name"] = "MrClockBot"
    # Update availability is shown to the Owner only, like the update pages themselves.
    if not is_platform_admin(ctx.get("staff")):
        ctx["update"] = None
    # Sidebar update badge — prefer explicit context, else request.state, else cache peek.
    elif "update" not in ctx:
        upd = getattr(request.state, "panel_update", None)
        if upd is None:
            try:
                from app.services.updates import peek_update_cache

                upd = peek_update_cache()
            except Exception:
                upd = None
        if upd is not None:
            ctx["update"] = upd
    if "tickets_unread" not in ctx:
        ctx["tickets_unread"] = int(getattr(request.state, "panel_tickets_unread", 0) or 0)
    # The inbox page counts its own items; every other page uses the count read during authentication.
    if "inbox_badge_count" not in ctx:
        inbox_count = ctx.get("inbox_count", getattr(request.state, "panel_inbox_count", 0))
        ctx["inbox_badge_count"] = max(0, int(inbox_count or 0))
    if "inbox_alert" not in ctx:
        ctx["inbox_alert"] = ctx["inbox_badge_count"] > 0
    if "cancel_alert" not in ctx:
        ctx["cancel_alert"] = bool(getattr(request.state, "panel_cancel_alert", False))
    if "work_counts" not in ctx:
        ctx["work_counts"] = getattr(request.state, "panel_work_counts", NO_WORK)
        ctx["nav_counts"] = ctx["work_counts"].by_flag(unread_tickets=ctx["tickets_unread"])
    # Keep env global fresh too — macros import without ``with context``.
    topics = _load_guide_topics()
    templates.env.globals["guide_topics"] = topics
    ctx.setdefault("guide_topics", topics)
    if "page_guide" not in ctx:
        topic_id = guide_topic_id(request.url.path, request.query_params.get("tab") or "")
        ctx["page_guide"] = {**topics[topic_id], "id": topic_id} if topic_id in topics else None
    if ctx.get("staff") and "identity" not in ctx:
        try:
            from app.services.identity_chrome import hierarchy_identity

            ctx["identity"] = hierarchy_identity(ctx.get("staff"))
        except Exception:
            ctx["identity"] = {}
    if ctx.get("staff") and "is_owner" not in ctx:
        try:
            from app.services.platform_identity import is_explicit_owner_staff

            ctx["is_owner"] = bool(is_explicit_owner_staff(ctx.get("staff")))
        except Exception:
            ctx["is_owner"] = False
    if ctx.get("staff") and "marketing_sections" not in ctx:
        try:
            from app.services.marketing_nav import marketing_sections

            ctx["marketing_sections"] = marketing_sections(ctx.get("staff"))
        except Exception:
            logging.getLogger(__name__).warning("marketing nav resolution failed", exc_info=True)
            ctx["marketing_sections"] = ()
    if ctx.get("staff") and "tool_sections" not in ctx:
        ctx["tool_sections"] = tool_sections(ctx.get("staff"))
    if ctx.get("staff") and "nav" not in ctx:
        ctx["nav"] = nav_for_request(request, ctx["staff"])
    response = templates.TemplateResponse(request, name, ctx, status_code=status_code)
    try:
        from app.services.csrf import CSRF_COOKIE, ensure_csrf_token

        token = ensure_csrf_token(request)
        if getattr(request.state, "csrf_token_set", False) or CSRF_COOKIE not in request.cookies:
            response.set_cookie(
                CSRF_COOKIE,
                token,
                httponly=False,  # panel.js reads meta/cookie for XHR; value is not a secret session
                samesite="lax",  # match session cookie; strict dropped csrf after cross-site landings
                secure=_cookie_secure(request),
                max_age=60 * 60 * 12,
                path="/",
            )
            request.state.csrf_token_set = False
    except Exception:
        logger.debug("render: ignored failure", exc_info=True)
    return response


from app.api.login_pages import register_login_pages
from app.api.platform_settings_pages import register_platform_settings_pages


def _redirect_msg(path: str, *, ok: str | None = None, err: str | None = None) -> RedirectResponse:
    q = []
    if ok:
        q.append(f"ok={quote(ok)}")
    if err:
        q.append(f"err={quote(err)}")
    # Bust caches that key only on stable ?ok= text (table must refresh with flash)
    q.append(f"_={int(time.time())}")
    sep = "&" if "?" in path else "?"
    url = f"{path}{sep}{'&'.join(q)}"
    return RedirectResponse(url, status_code=303)


SESSION_MAX_AGE = 60 * 60 * 24 * 7
# Shop media is shown inline, never run: no scripts, no requests, a unique opaque origin.
PUBLIC_UPLOADS_CSP = "default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'; sandbox"




def _cookie_secure(request: Request) -> bool:
    """Secure cookies whenever the browser reached the panel over HTTPS.

    That includes TLS ended by a reverse proxy the operator trusts (``TRUST_PROXY``), where the
    panel's own certificate is off; the cookies must not then travel over plain HTTP.
    """
    if request.url.scheme == "https":
        return True
    if not get_settings().trust_proxy:
        return False
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return forwarded == "https"


def _hsts_allowed(request: Request) -> bool:
    """HSTS (with includeSubDomains) only while the panel serves its own certificate."""
    try:
        from app.services.ssl_certs import https_is_active

        if not https_is_active():
            return False
    except Exception:
        logger.debug("_hsts_allowed: ignored failure", exc_info=True)
        return False
    return _cookie_secure(request)


def _panel_redirect(request: Request, path: str, *, status_code: int = 303) -> RedirectResponse:
    """Redirect using HTTP until HTTPS is live; then use the public HTTPS base.

    Must never raise — a failure here 500s login/logout landing for every role.
    """
    if not path.startswith("/"):
        path = "/" + path
    try:
        from app.services.ssl_certs import https_is_active, public_panel_base_url

        if https_is_active():
            base = (public_panel_base_url() or "").rstrip("/")
            if base:
                return RedirectResponse(f"{base}{path}", status_code=status_code)
    except Exception:
        logging.getLogger(__name__).exception("_panel_redirect https probe failed")
    # Never trust the request Host header for absolute redirects (open-redirect /
    # cache-poisoning). Prefer configured PUBLIC_BASE_URL, else a relative redirect.
    try:
        from app.services.ssl_certs import public_panel_base_url

        base = (public_panel_base_url() or "").rstrip("/")
        if base:
            return RedirectResponse(f"{base}{path}", status_code=status_code)
    except Exception:
        logging.getLogger(__name__).exception("_panel_redirect public base fallback failed")
    return RedirectResponse(path, status_code=status_code)


def create_api_app(lifespan=None) -> FastAPI:
    """Build the panel FastAPI app (routing + middleware factory).

    Prefer extracting cohesive helpers into ``app.api.*`` modules (e.g.
    ``login_guard``) rather than growing this file further. Domain page
    routers already live under ``register_*_pages``.
    """
    app = FastAPI(
        title="PGClockBot Panel", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan, **telemetry_options()
    )
    class _PublicUploads(StaticFiles):
        """Public shop media only — never serve private ticket attachments.

        Every file is served under a sandboxing CSP: an HTML or SVG file that reached the folder
        (a restored backup copies it as it is) opens without scripts and outside the panel's
        origin, so it cannot act with an admin's session. Images embedded with ``<img>`` are
        not affected.
        """

        async def get_response(self, path, scope):  # type: ignore[override]
            rel = (path or "").lstrip("/").replace("\\", "/")
            if rel == "tickets" or rel.startswith("tickets/"):
                from starlette.responses import Response

                return Response(status_code=404)
            response = await super().get_response(path, scope)
            response.headers["Content-Security-Policy"] = PUBLIC_UPLOADS_CSP
            return response

    app.mount("/static", PanelStatic(directory=str(WEB_DIR / "static")), name="static")
    guide_dir = WEB_DIR / "static" / "guide"
    if guide_dir.is_dir():
        app.mount(
            "/help",
            GuideStatic(directory=str(guide_dir), html=True),
            name="help_docs",
        )

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        DATA_DIR.chmod(0o700)
    except OSError:
        pass
    uploads_dir = DATA_DIR / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    # CRITICAL: never mount DATA_DIR itself — that would expose bot.db, backups, web_admin.json
    app.mount("/media/uploads", _PublicUploads(directory=str(uploads_dir)), name="media_uploads")
    try:
        from app.services.ssl_certs import WEBROOT_DIR
        from app.services.ssl_certs import ensure_dirs as ensure_ssl_dirs

        ensure_ssl_dirs()
        acme_dir = WEBROOT_DIR / ".well-known" / "acme-challenge"
        app.mount(
            "/.well-known/acme-challenge",
            StaticFiles(directory=str(acme_dir)),
            name="acme_challenge",
        )
    except Exception:
        logger.debug("create_api_app: ignored failure", exc_info=True)

    def get_signer() -> URLSafeTimedSerializer:
        # Never fall back to a hardcoded or process-only secret.
        secret = ensure_web_secret()
        if not secret:
            from app.services.setup_wizard import WebSecretPersistenceError

            raise WebSecretPersistenceError(
                "WEB_SECRET is missing and could not be persisted. "
                "Set WEB_SECRET in the environment or make .env writable."
            )
        return URLSafeTimedSerializer(secret, salt="pgclock-session")

    async def get_db():
        async with SessionLocal() as session:
            try:
                yield session
            except Exception:
                from app.services.db_safe import rollback_quiet

                await rollback_quiet(session)
                raise

    def get_session_user(request: Request) -> Optional[dict]:
        cookie = request.cookies.get("session")
        if not cookie:
            return None
        try:
            data = get_signer().loads(cookie, max_age=SESSION_MAX_AGE)
        except (BadSignature, BadTimeSignature):
            return None
        except Exception:
            logging.getLogger(__name__).exception("get_session_user signer/load failed")
            return None
        if not isinstance(data, dict):
            return None
        # Admin sessions bind to web_admin.json token — password/username change revokes them
        if data.get("role") == "admin":
            try:
                expected = admin_session_version()
            except Exception:
                logging.getLogger(__name__).exception("admin_session_version failed")
                return None
            if not expected or data.get("sv") != expected:
                return None
        return data

    async def require_staff(
        request: Request,
        session: AsyncSession = Depends(get_db),
    ) -> dict:
        user = get_session_user(request)
        if not user or user.get("role") not in {
            "admin",
            "reseller",
            "pg_staff",
            "principal",
        }:
            raise NotAuthenticated()
        if not await session_counts(session, user):
            raise NotAuthenticated(login_error="این نشست بسته شده است؛ دوباره وارد شوید.")
        request.state.session_payload = dict(user)
        if user.get("role") == "reseller":
            from sqlalchemy import select

            from app.db.models import ResellerProfile
            from app.services.resellers import setup_is_complete

            bot_user_id = user.get("bot_user_id")
            if not bot_user_id:
                raise NotAuthenticated()
            result = await session.execute(
                select(ResellerProfile).where(ResellerProfile.user_id == int(bot_user_id))
            )
            profile = result.scalar_one_or_none()
            if profile and await shop_has_ended(session, profile):
                raise NotAuthenticated(login_error=SHOP_ENDED_WEB)
            if not profile or not profile.is_active or not setup_is_complete(profile):
                from app.services.pg_staff_access import PG_ACCESS_DENIED_MSG

                raise NotAuthenticated(login_error=PG_ACCESS_DENIED_MSG)
            # Password change invalidates older cookies
            pwd = (profile.web_password_hash or "")[:24]
            if not pwd or user.get("pv") != pwd:
                raise NotAuthenticated()
            # Live PasarGuard gate when linked to a PG admin
            if profile.pg_admin_username:
                from app.services.pg_staff_access import enforce_pg_admin_web_gate

                allowed, deny_msg = await enforce_pg_admin_web_gate(
                    session, profile.pg_admin_username, revoke_if_missing=True
                )
                if not allowed:
                    raise NotAuthenticated(login_error=deny_msg)
            # Always re-read ACL from DB — never trust stale cookie permissions.
            # Must match Bot has_bot_perm / authz.resolve_shop_permissions_from_profile
            # (empty string = intentional deny; None = DEFAULT).
            from app.services.authz import resolve_shop_permissions_from_profile

            user = dict(user)
            resolved = resolve_shop_permissions_from_profile(profile)
            user["permissions"] = list(resolved or [])
            user["bot_user_id"] = int(bot_user_id)
            if profile.pg_admin_username:
                user["pg_admin_username"] = profile.pg_admin_username
            # Live GET /api/admin nested role — same source as quota boxes.
            from app.services.pg_access import enrich_staff_pg_from_role, resolve_acl_from_client

            pg_client = None
            if profile.pg_admin_username:
                try:
                    from app.services.pasarguard import get_pg_for_reseller

                    pg_client = await get_pg_for_reseller(session, int(profile.user_id))
                except Exception:
                    pg_client = None
            user.pop("pg_permissions", None)
            if pg_client is not None:
                features, role, _admin = await resolve_acl_from_client(
                    pg_client, username=profile.pg_admin_username
                )
                user = enrich_staff_pg_from_role(user, features, role)
                if isinstance(role, dict) and role.get("id") is not None:
                    try:
                        user["pg_role_id"] = int(role["id"])
                    except (TypeError, ValueError):
                        pass
            elif profile.pg_role_id:
                user["pg_role_id"] = int(profile.pg_role_id)
            user = apply_pg_panel_access(user, profile)
            # Principal from the server-loaded ResellerProfile only.
            # Cookie org_principal_id / parent / depth / scope are not selectors.
            from app.services.org_principals import (
                attach_org_principal_fields,
                bind_reseller_profile_principal,
            )
            from app.services.org_scope import visible_principal_ids

            user.pop("org_principal_id", None)
            user.pop("org_parent_id", None)
            user.pop("org_depth", None)
            user.pop("org_visible_principal_ids", None)
            user.pop("web_owner", None)
            user["reseller_profile_id"] = int(profile.id)
            principal = await bind_reseller_profile_principal(session, profile)
            if principal is None:
                raise NotAuthenticated()
            visible = await visible_principal_ids(session, principal)
            user = attach_org_principal_fields(
                user, principal, visible_principal_ids=visible
            )
        elif user.get("role") == "pg_staff":
            from app.services.pg_access import enrich_staff_pg_from_role, resolve_acl_from_client
            from app.services.pg_staff_access import (
                PG_ACCESS_DENIED_MSG,
                access_by_web_username,
                enforce_pg_admin_web_gate,
                staff_has_pg_auth_secret,
            )

            web_u = (user.get("username") or "").strip().lower()
            row = await access_by_web_username(session, web_u)
            if not row or not row.is_active:
                raise NotAuthenticated(login_error=PG_ACCESS_DENIED_MSG)
            pwd = (row.web_password_hash or "")[:24]
            if not pwd or user.get("pv") != pwd:
                raise NotAuthenticated()
            allowed, deny_msg = await enforce_pg_admin_web_gate(
                session, row.pg_username, revoke_if_missing=True
            )
            if not allowed:
                # Gate may have revoked the row — deny without a second DB round-trip
                raise NotAuthenticated(login_error=deny_msg)
            user = dict(user)
            user["permissions"] = []
            user["pg_admin_username"] = row.pg_username
            user["pg_staff_id"] = int(row.id)
            # Phase C5: advertise stored PG auth (API key or password)
            user["pg_credentials_ready"] = staff_has_pg_auth_secret(row)
            if row.pg_role_id:
                user["pg_role_id"] = int(row.pg_role_id)
            pg_client = None
            try:
                from app.services.pasarguard import get_pg_for_staff

                pg_client = await get_pg_for_staff(session, staff_id=int(row.id))
            except Exception:
                pg_client = None
            user.pop("pg_permissions", None)
            features, role = [], None
            if pg_client is not None:
                features, role, _admin = await resolve_acl_from_client(
                    pg_client, username=row.pg_username
                )
            user = enrich_staff_pg_from_role(user, features, role)
            if isinstance(role, dict) and role.get("id") is not None:
                try:
                    user["pg_role_id"] = int(role["id"])
                except (TypeError, ValueError):
                    pass
            if not (user.get("pg_permissions") or []):
                # No mapped features → deny panel use
                raise NotAuthenticated(login_error=PG_ACCESS_DENIED_MSG)
            # Phase 1G: pg_staff without an existing OrgPrincipal → DENY (no role fallback).
            from app.services.org_principals import (
                attach_org_principal_fields,
                resolve_org_principal_for_staff,
            )
            from app.services.org_scope import visible_principal_ids

            principal = await resolve_org_principal_for_staff(session, user)
            if principal is None:
                raise NotAuthenticated(login_error=PG_ACCESS_DENIED_MSG)
            visible = await visible_principal_ids(session, principal)
            user = attach_org_principal_fields(
                user, principal, visible_principal_ids=visible
            )
        elif user.get("role") == "principal":
            # Phase 2B: Level-1 OrgPrincipal Web identity — resolve server-side only.
            from app.services.principal_web_identity import (
                PrincipalWebIdentityError,
                resolve_principal_web_session,
            )

            try:
                user = await resolve_principal_web_session(session, user)
            except PrincipalWebIdentityError as exc:
                raise NotAuthenticated(login_error=exc.message) from exc
        elif user.get("role") == "admin":
            # Hybrid Owner: shop stays full; PG menus/actions follow env PG role.
            # C2/1G: bind Web Owner session to explicit Org Owner principal (not role alone).
            from app.services.org_principals import (
                attach_org_principal_fields,
                resolve_org_principal_for_staff,
            )
            from app.services.org_scope import visible_principal_ids
            from app.services.pg_access import enrich_platform_admin_staff

            user = await enrich_platform_admin_staff(dict(user))
            # Valid admin cookie is always web_admin.json-bound (sv check above).
            user["web_owner"] = True
            principal = await resolve_org_principal_for_staff(session, user)
            if principal is None:
                raise NotAuthenticated()
            visible = await visible_principal_ids(session, principal)
            user = attach_org_principal_fields(
                user, principal, visible_principal_ids=visible
            )
        user = await attach_family_rights(session, user)
        await attach_sidebar_counts(session, request, user)
        from app.services.db_safe import recover_session

        await recover_session(session)
        # Header brand of the shop this person works for (default on any failure).
        request.state.panel_brand = await brand_for_staff(session, user)
        # The owner's page order and size of the phone bar (cached; the defaults on any failure).
        request.state.bar_look = await load_bar_look(session)
        # The assistant's button is drawn for the owner, and only while the assistant is on.
        request.state.assistant_button = is_explicit_owner_staff(user) and await assistant_button_visible(session)
        finish_panel_authentication(request)
        return user

    async def require_admin(
        request: Request,
        session: AsyncSession = Depends(get_db),
    ) -> dict:
        from app.services.platform_identity import is_explicit_owner_staff

        user = await require_staff(request, session)
        # C2: role=admin alone is not Owner — require attached Owner principal.
        if user.get("role") != "admin" or not is_explicit_owner_staff(user):
            raise NotAdmin()
        return user

    def require_perm(perm: str):
        async def _dep(
            request: Request,
            session: AsyncSession = Depends(get_db),
        ) -> dict:
            from app.services.authz import authz_from_staff, can_shop

            user = await require_staff(request, session)
            if not can_shop(authz_from_staff(user), perm):
                raise NotAdmin()
            return user

        return _dep

    def _refuse_pg_page(request: Request, user: dict, features: list[str]) -> NoReturn:
        """Send the person to a PasarGuard page they may open, or say why there is none."""
        home = live_pg_home(features)
        if home is None or home == request.url.path:
            raise PgPagesUnavailable(user)
        raise NotAdmin(redirect=home)

    def require_pg_perm(perm: str):
        """Require mapped PG feature (Hybrid: Owner also clamped to env PG role).

        Phase 2C: Level-1 Principals use the same PG page keys + local safety.
        """

        async def _dep(
            request: Request,
            session: AsyncSession = Depends(get_db),
        ) -> dict:
            from app.services.authz import authz_from_staff, can_pg_page, is_platform_admin
            from app.services.pg_read import effective_pg_menu_keys
            from app.services.principal_pg_authz import (
                is_level1_principal_staff,
                staff_may_pg_page,
            )

            user = await require_staff(request, session)
            if is_pg_panel_blocked(user) and not staff_may_pg_page(user, perm):
                raise NotAdmin(redirect="/home")
            ctx = authz_from_staff(user)
            if is_level1_principal_staff(user):
                if not staff_may_pg_page(user, perm):
                    features = list(ctx.pg_permissions)
                    _refuse_pg_page(request, user, features)
                return user
            if not can_pg_page(ctx, perm):
                features = list(ctx.pg_permissions)
                # Platform admin without PG features → shop home, not logout
                if is_platform_admin(ctx) and not features:
                    raise NotAdmin(redirect="/home")
                _refuse_pg_page(request, user, features)
            # C1: uncredentialed pg_staff may only open overview (menu clamp alone is insufficient)
            if not is_platform_admin(ctx):
                allowed = set(effective_pg_menu_keys(user))
                if perm not in allowed:
                    raise NotAdmin(redirect="/pg")
            return user

        return _dep

    register_restore_gate(app)

    @app.middleware("http")
    async def setup_gate(request: Request, call_next):
        path = request.url.path
        complete = is_setup_complete()

        if complete:
            if path == "/setup" or path.startswith("/setup/"):
                return RedirectResponse("/", status_code=303)
            return await call_next(request)

        # First-run: only wizard + static/health. Everything else → /
        allowed = (
            path == "/"
            or path == "/setup"
            or path.startswith("/setup/")
            or path.startswith("/static")
            or path.startswith("/help")
            or path.startswith("/.well-known/")
            or path.startswith("/pwa/")
            or path == "/health"
            or path == "/sw.js"
            or path == "/manifest.webmanifest"
        )
        if not allowed:
            return RedirectResponse("/", status_code=303)

        # Protect open wizard from remote takeover with a one-time gate token
        needs_gate = path == "/" or path == "/setup" or path.startswith("/setup/")
        if needs_gate and not is_migration_sender(request):
            gate_q = (request.query_params.get("gate") or "").strip()
            gate_c = (request.cookies.get("setup_gate") or "").strip()
            q_ok = bool(gate_q) and setup_gate_ok(gate_q)
            c_ok = bool(gate_c) and setup_gate_ok(gate_c)
            local_ok = is_local_setup_client(_client_ip(request))
            if q_ok or c_ok or local_ok:
                response = await call_next(request)
                cookie_ttl = setup_gate_cookie_max_age()
                tok = ensure_setup_gate_token()
                if local_ok and not c_ok and tok and cookie_ttl > 0:
                    response.set_cookie(
                        "setup_gate",
                        tok,
                        httponly=True,
                        samesite="strict",
                        secure=_cookie_secure(request),
                        max_age=cookie_ttl,
                        path="/",
                    )
                elif q_ok and not c_ok:
                    new_tok = rotate_setup_gate_token()
                    cookie_ttl = setup_gate_cookie_max_age()
                    if new_tok and cookie_ttl > 0:
                        response.set_cookie(
                            "setup_gate",
                            new_tok,
                            httponly=True,
                            samesite="strict",
                            secure=_cookie_secure(request),
                            max_age=cookie_ttl,
                            path="/",
                        )
                return response
            return render_panel_status(
                request,
                code=403,
                title="راه‌اندازی اولیه",
                message=(
                    "برای امنیت، دسترسی اینترنتی به ویزارد راه‌اندازی فقط با "
                    "لینک یک‌بارمصرف نصب ممکن است (حدود ۱۵ دقیقه اعتبار؛ "
                    "بعد از اتمام راه‌اندازی غیرفعال می‌شود)."
                ),
                primary_href="",
                secondary_href="",
                guide_heading="چطور توکن / لینک راه‌اندازی بگیرم؟",
                guide_steps=[
                    {
                        "title": "۱. به سرور وصل شوید",
                        "body": "با SSH به همان سروری که PGClockBot روی آن نصب است وارد شوید.",
                    },
                    {
                        "title": "۲. وارد پوشهٔ نصب شوید و وضعیت را چاپ کنید",
                        "body": (
                            "<code dir=\"ltr\">pgclock.sh</code> فقط داخل پوشهٔ پروژه کار می‌کند. "
                            "اول با دستور زیر وارد همان پوشه شوید، بعد وضعیت را بگیرید "
                            "(لینک یک‌بارمصرف راه‌اندازی را نشان می‌دهد):"
                        ),
                    },
                    {
                        "title": "۳. لینک را در مرورگر باز کنید",
                        "body": (
                            "آدرسی که شامل پارامتر "
                            "<code dir=\"ltr\">?gate=…</code> "
                            "است را کپی کنید. همان مقدار "
                            "<code dir=\"ltr\">gate</code> "
                            "توکن شماست — آن را در نوار آدرس مرورگر باز کنید."
                        ),
                    },
                ],
                code_block=(
                    'cd "$(cat /usr/local/lib/pgclockbot/install_root)"\n'
                    "bash pgclock.sh status"
                ),
                guide_note=(
                    "اگر مسیر بالا خطا داد، معمولاً "
                    "<code dir=\"ltr\">cd /root/PGClockBot</code> "
                    "یا "
                    "<code dir=\"ltr\">cd ~/PGClockBot</code> "
                    "است. بدون ورود به پوشه هم می‌توانید از هر جا "
                    "<code dir=\"ltr\">pgclock status</code> "
                    "بزنید. از خود سرور با "
                    "<code dir=\"ltr\">127.0.0.1</code> "
                    "یا "
                    "<code dir=\"ltr\">::1</code> "
                    "بدون لینک هم باز می‌شود. دسترسی از راه دور حتماً به "
                    "<code dir=\"ltr\">?gate=…</code> "
                    "نیاز دارد."
                ),
                footer="بعد از اتمام راه‌اندازی، این لینک و توکن دیگر کار نمی‌کنند.",
            )
        return await call_next(request)

    @app.middleware("http")
    async def csrf_origin_guard(request: Request, call_next):
        """Reject cross-site unsafe requests that carry a session cookie (defense-in-depth).

        Authenticated panel mutations also require a double-submit CSRF token
        (cookie ``csrf`` matching form field / ``X-CSRF-Token``).
        """
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            has_session = bool(request.cookies.get("session") or request.cookies.get("setup_gate"))
            if has_session:
                path_now = request.url.path

                def _csrf_reject(message: str, *, token_fail: bool = False):
                    # Panel AJAX clients expect JSON — HTML 403 made res.json() throw
                    # and only showed a generic failure.
                    # token_fail marks double-submit mismatch (CSRF token rejected).
                    accept = (request.headers.get("accept") or "").lower()
                    ctype = (request.headers.get("content-type") or "").lower()
                    xrw = (request.headers.get("x-requested-with") or "").lower()
                    wants_json = (
                        path_now.startswith("/update/")
                        or path_now.startswith("/backup/")
                        or path_now.startswith("/api/")
                        or "application/json" in accept
                        or "application/json" in ctype
                        or xrw in {"fetch", "xmlhttprequest", "setup-probe"}
                    )
                    if wants_json:
                        return JSONResponse(
                            {"ok": False, "error": message},
                            status_code=403,
                        )
                    if request_error_audience(request) is ErrorAudience.CUSTOMER:
                        return render_customer_error(request, status_code=403)
                    return render_panel_status(
                        request,
                        code=403,
                        title="درخواست امنیتی رد شد",
                        message=message,
                        primary_href="/login",
                        primary_label="صفحه ورود",
                        secondary_href="/",
                        secondary_label="تلاش دوباره",
                        footer=(
                            "صفحه را تازه کنید و دوباره ارسال کنید. "
                            "اگر ادامه داشت، از حساب خارج شوید و دوباره وارد شوید."
                        ),
                    )

                origin = request.headers.get("origin")
                referer = request.headers.get("referer")
                host = request.headers.get("host")
                # Require Origin or Referer for cookie-authenticated mutations
                if not origin and not referer:
                    return _csrf_reject(
                        "درخواست امنیتی رد شد؛ صفحه را تازه کنید و دوباره تلاش کنید."
                    )
                allowed = (
                    request_host_allowed(host, origin)
                    or request_host_allowed(host, referer)
                )
                if not allowed:
                    # Prefer configured public host over raw Host (Host can be spoofed
                    # when the panel is reached via an unexpected name).
                    try:
                        from urllib.parse import urlparse

                        from app.services.ssl_certs import public_panel_base_url

                        pub = (public_panel_base_url() or "").strip()
                        pub_host = urlparse(pub).netloc if pub else ""
                        if pub_host and (
                            request_host_allowed(pub_host, origin)
                            or request_host_allowed(pub_host, referer)
                        ):
                            allowed = True
                    except Exception:
                        logger.debug("csrf_origin_guard: ignored failure", exc_info=True)
                if not allowed:
                    return _csrf_reject(
                        "درخواست امنیتی رد شد؛ صفحه را تازه کنید و دوباره تلاش کنید."
                    )
                # Token check for logged-in panel sessions only — never for /login
                # (stale/expired session cookies must not block re-authentication).
                # Mini App POSTs authenticate via Telegram initData, not the panel
                # session cookie; skip the double-submit token there so a leftover
                # panel login in the same browser cannot block /api/mini/*.
                if request.cookies.get("session") and path_now not in {
                    "/login",
                    "/setup",
                    "/setup/save",
                } and not path_now.startswith("/api/mini"):
                    from app.services.csrf import (
                        CSRF_COOKIE,
                        csrf_tokens_match,
                        extract_csrf_from_request,
                    )

                    cookie_tok = (request.cookies.get(CSRF_COOKIE) or "").strip()
                    submitted = await extract_csrf_from_request(request)
                    if not csrf_tokens_match(cookie_tok, submitted):
                        return _csrf_reject(
                            "نشست امنیتی منقضی شده؛ صفحه را تازه کنید و دوباره تلاش کنید.",
                            token_fail=True,
                        )
        path = request.url.path
        if request.method == "POST" and path in {"/login", "/setup", "/setup/save", "/"}:
            if not content_length_ok(request.headers.get("content-length"), PUBLIC_FORM_MAX_BODY_BYTES):
                return render_panel_status(
                    request,
                    code=413,
                    title="درخواست خیلی بزرگ است",
                    message="حجم دادهٔ ارسالی از حد مجاز بیشتر است. صفحه را تازه کنید و دوباره تلاش کنید.",
                    primary_href="/",
                    primary_label="تلاش دوباره",
                    secondary_href="",
                )
        return await call_next(request)

    @app.middleware("http")
    async def panel_timing_middleware(request: Request, call_next):
        """Observation-only timing for panel HTML/JSON — never touches auth/ACL."""
        from app.services.panel_timing import (
            begin,
            finish_log,
            server_timing_header,
            should_time,
        )

        if request.method != "GET" or not should_time(request.url.path):
            return await call_next(request)
        begin(request)
        response = await call_next(request)
        snap = finish_log(request, status_code=getattr(response, "status_code", 0) or 0)
        hdr = server_timing_header(snap)
        if hdr:
            response.headers.setdefault("Server-Timing", hdr)
        return response

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        import secrets as _secrets

        if not getattr(request.state, "csp_nonce", None):
            request.state.csp_nonce = _secrets.token_urlsafe(16)
        set_request_nonce(request.state.csp_nonce)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        is_miniapp = request.url.path.startswith("/miniapp")
        # Mini App opens inside Telegram WebView — allow framing only there
        if is_miniapp:
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
        else:
            response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        # COOP can interfere with Telegram WebView initData injection on some
        # clients when the Mini App is opened from a ReplyKeyboard web_app button.
        if not is_miniapp:
            response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        # Browsers ignore 'unsafe-inline' next to a nonce: only scripts written in the templates
        # run inline (see ``csp_nonce``); it stays for browsers that do not know nonces.
        if not request.url.path.startswith("/static") and not request.url.path.startswith("/media"):
            nonce = getattr(request.state, "csp_nonce", "") or ""
            nonce_src = f" 'nonce-{nonce}'" if nonce else ""
            script_src = f"script-src 'self'{nonce_src} 'unsafe-inline'"
            frame_ancestors = "frame-ancestors 'none'"
            # Mini App needs Telegram WebApp SDK (+ Telegram may embed the sheet)
            if is_miniapp:
                script_src = (
                    f"script-src 'self'{nonce_src} 'unsafe-inline' https://telegram.org"
                )
                frame_ancestors = (
                    "frame-ancestors 'self' https://web.telegram.org https://telegram.org"
                )
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: blob:; "
                "style-src 'self' 'unsafe-inline'; "
                f"{script_src}; "
                "font-src 'self' data:; connect-src 'self'; "
                f"{frame_ancestors}; base-uri 'self'; form-action 'self'",
            )
        path = request.url.path
        ct = (response.headers.get("content-type") or "").lower()
        # Authenticated panel HTML must never be cached — flash + table must stay in sync
        if "text/html" in ct:
            response.headers["Cache-Control"] = "no-store, private"
            response.headers["Pragma"] = "no-cache"
        elif path in {"/login", "/setup", "/security"} or path.startswith("/setup/"):
            response.headers["Cache-Control"] = "no-store, private"
            response.headers["Pragma"] = "no-cache"
        if _hsts_allowed(request):
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @app.exception_handler(NotAuthenticated)
    async def _unauth(request: Request, exc: NotAuthenticated):
        err = getattr(exc, "login_error", None) or getattr(exc, "message", None)
        # Always clear the session cookie so stale roles (e.g. pg_staff after
        # conversion to reseller) cannot loop /login ↔ /dashboard.
        target = f"/login?err={quote(str(err), safe='')}" if err else "/login"
        resp = RedirectResponse(target, status_code=303)
        resp.delete_cookie("session", path="/")
        return resp

    register_pg_no_access(app)

    @app.exception_handler(NotAdmin)
    async def _not_admin(request: Request, exc: NotAdmin):
        # Prefer live-ACL redirect from the dependency that raised (avoids stale cookie loops).
        live = getattr(exc, "redirect", None)
        if live:
            if live != request.url.path:
                return RedirectResponse(live, status_code=303)
            return RedirectResponse("/logout", status_code=303)
        user = None
        try:
            cookie = request.cookies.get("session")
            if cookie:
                user = get_signer().loads(cookie, max_age=SESSION_MAX_AGE)
        except Exception:
            user = None
        role = (user or {}).get("role")
        if role in {"reseller", "pg_staff", "principal"}:
            pg = (user or {}).get("pg_permissions") or []
            if role in {"pg_staff", "principal"}:
                return RedirectResponse("/pg", status_code=303)
            for path in (
                "/home",
                "/pg/users" if "pg_users" in pg else None,
                "/pg" if pg else None,
            ):
                if path and path != request.url.path:
                    return RedirectResponse(path, status_code=303)
            perms = (user or {}).get("permissions") or []
            for path, key in (
                ("/home", "dashboard"),
                ("/dashboard", "dashboard"),
                ("/plans", "plans"),
                ("/finance", "orders"),
                ("/finance", "payments"),
                ("/tickets", "tickets"),
                ("/loyalty", "loyalty"),
                ("/shop-settings", "shop_settings"),
            ):
                if key in perms and path != request.url.path:
                    return RedirectResponse(path, status_code=303)
            return RedirectResponse("/home", status_code=303)
        return RedirectResponse("/home", status_code=303)

    def _status_page(
        request: Request,
        *,
        code: int,
        title: str,
        message: str,
        ref: str | None = None,
        primary_href: str = "/home",
        primary_label: str = "صفحهٔ اول",
        secondary_href: str = "/logout",
        secondary_label: str = "خروج",
    ):
        return render_panel_status(
            request,
            code=code,
            title=title,
            message=message,
            ref=ref,
            primary_href=primary_href,
            primary_label=primary_label,
            secondary_href=secondary_href,
            secondary_label=secondary_label,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_exc(request: Request, exc: StarletteHTTPException):
        accept = (request.headers.get("accept") or "").lower()
        wants_json = (
            "application/json" in accept
            or request.url.path.startswith("/api")
            or request.url.path.endswith(".json")
        )
        if wants_json:
            detail = exc.detail if isinstance(exc.detail, (str, dict, list)) else "خطا"
            return JSONResponse({"detail": detail}, status_code=exc.status_code)
        if request_error_audience(request) is ErrorAudience.CUSTOMER:
            return render_customer_error(request, status_code=exc.status_code)
        if exc.status_code == 404:
            return _status_page(
                request,
                code=404,
                title="صفحه پیدا نشد",
                message="این آدرس وجود ندارد یا جابه‌جا شده است.",
                primary_href="/home",
                primary_label="صفحهٔ اول",
                secondary_href="/login",
                secondary_label="صفحه ورود",
            )
        if exc.status_code in {401, 403}:
            return _status_page(
                request,
                code=exc.status_code,
                title="دسترسی مجاز نیست",
                message="برای دیدن این بخش وارد شوید یا سطح دسترسی کافی ندارید.",
                primary_href="/login",
                primary_label="صفحه ورود",
                secondary_href="/logout",
                secondary_label="خروج",
            )
        if exc.status_code == 405:
            # Usually a GET on a POST-only mutation URL (delete admin/plan).
            safe_back = "/"
            ref = (request.headers.get("referer") or "").strip()
            if ref:
                try:
                    from urllib.parse import urlparse

                    host = (request.headers.get("host") or "").split(":")[0].lower()
                    parsed = urlparse(ref)
                    ref_host = (parsed.hostname or "").lower()
                    if parsed.scheme in {"http", "https"} and (
                        not host or not ref_host or ref_host == host
                    ):
                        path = parsed.path or "/"
                        if path.startswith("/") and not path.startswith("//"):
                            safe_back = path + (
                                ("?" + parsed.query) if parsed.query else ""
                            )
                except Exception:
                    safe_back = "/"
            return _status_page(
                request,
                code=405,
                title="این عملیات از این آدرس ممکن نیست",
                message=(
                    "حذف ادمین یا پلن فقط با دکمهٔ حذف داخل پنل انجام می‌شود. "
                    "به لیست برگردید و دوباره از همان دکمه اقدام کنید."
                ),
                primary_href=safe_back if safe_back != "/" else "/home",
                primary_label="بازگشت",
                secondary_href="/home",
                secondary_label="داشبورد",
            )
        # Other HTTP errors → branded status without leaking details
        msg = "درخواست قابل انجام نیست."
        if isinstance(exc.detail, str) and exc.detail and len(exc.detail) < 120:
            # Only safe short Persian product messages (no traces)
            if not any(c in exc.detail for c in ("\n", "Traceback", "/", "\\")):
                msg = exc.detail
        return _status_page(
            request,
            code=exc.status_code,
            title="خطا",
            message=msg,
            primary_href="/home",
            primary_label="صفحهٔ اول",
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        """Last-resort HTML/JSON 500 — log server-side only; never echo secrets/traces."""
        import uuid

        ref = uuid.uuid4().hex[:8]
        logging.getLogger(__name__).exception(
            "unhandled error ref=%s method=%s path=%s",
            ref,
            request.method,
            request.url.path,
        )
        accept = (request.headers.get("accept") or "").lower()
        wants_json = (
            "application/json" in accept
            or request.url.path.startswith("/home/metrics")
            or request.url.path.startswith("/dashboard/metrics")
            or request.url.path.startswith("/pg/metrics")
            or request.url.path.startswith("/api")
            or request.url.path.endswith(".json")
        )
        if wants_json:
            return JSONResponse(
                {"detail": "خطای داخلی سرور", "ref": ref}, status_code=500
            )
        if request_error_audience(request) is ErrorAudience.CUSTOMER:
            return render_customer_error(request, status_code=500, ref=ref)
        return _status_page(
            request,
            code=500,
            title="خطای داخلی سرور",
            message="مشکلی پیش آمد. چند لحظه دیگر دوباره تلاش کنید.",
            ref=ref,
            primary_href="/login",
            primary_label="صفحه ورود",
            secondary_href="/logout",
            secondary_label="خروج",
        )

    register_home_pages(
        app,
        render=render,
        require_admin=require_admin,
        require_staff=require_staff,
        get_db=get_db,
    )
    from app.api.pg_link_pages import register_pg_link_pages

    register_pg_link_pages(app, require_admin=require_admin)
    register_dashboard_trend_pages(app, require_staff=require_staff, get_db=get_db)
    register_bot_overview_pages(
        app, render=render, require_perm=require_perm, require_admin=require_admin, get_db=get_db
    )
    register_pg_pages(
        app,
        render=render,
        require_pg_perm=require_pg_perm,
        get_db=get_db,
    )
    register_pg_extra_pages(app, render=render, require_pg_perm=require_pg_perm, get_db=get_db)
    from app.api.reseller_pages import register_reseller_pages
    from app.api.security import register_security_pages
    from app.api.shop_settings import register_shop_settings
    from app.api.user_pages import register_user_pages

    register_reseller_pages(
        app, render=render, require_admin=require_admin, require_staff=require_staff, get_db=get_db
    )
    from app.api.principal_pages import register_principal_pages

    register_principal_pages(
        app,
        render=render,
        require_admin=require_admin,
        require_staff=require_staff,
        get_db=get_db,
    )
    register_user_pages(
        app,
        render=render,
        require_admin=require_admin,
        require_perm=require_perm,
        get_db=get_db,
    )
    from app.api.bulk_pages import register_bulk_pages
    from app.api.plan_catalog_extras import register_plan_catalog_extras

    register_plan_catalog_extras(app, require_perm=require_perm, get_db=get_db)
    register_bulk_pages(
        app,
        require_admin=require_admin,
        require_perm=require_perm,
        require_pg_perm=require_pg_perm,
        require_staff=require_staff,
        get_db=get_db,
    )
    from app.api.finance_pages import register_finance_pages
    register_finance_pages(
        app,
        render=render,
        require_staff=require_staff,
        get_db=get_db,
    )
    from app.api.reseller_subscription_pages import register_reseller_subscription_pages
    register_reseller_subscription_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    from app.api.settlement_pages import register_settlement_pages

    register_settlement_pages(app, get_db=get_db)
    from app.api.ux20_pages import register_ux20_pages
    register_ux20_pages(
        app,
        render=render,
        require_staff=require_staff,
        require_admin=require_admin,
        get_db=get_db,
    )
    from app.api.delivery_failure_pages import register_delivery_failure_pages
    register_delivery_failure_pages(app, require_orders=require_perm("orders"), get_db=get_db)
    from app.api.user_link_search_pages import register_user_link_search_pages
    register_user_link_search_pages(app, require_perm=require_perm, get_db=get_db)
    from app.api.customer_plan_pages import register_customer_plan_pages
    register_customer_plan_pages(app, render=render, require_perm=require_perm, get_db=get_db)
    from app.api.service_shop_review_pages import register_service_shop_review_pages
    register_service_shop_review_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    from app.api.reseller_owner_link_pages import register_reseller_owner_link_pages
    register_reseller_owner_link_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    from app.api.reseller_settings_pages import register_reseller_settings_pages
    register_reseller_settings_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    from app.api.reseller_capacity_repair_pages import register_reseller_capacity_repair_pages
    register_reseller_capacity_repair_pages(app, require_staff=require_staff, get_db=get_db)
    register_shop_settings(
        app,
        render=render,
        require_staff=require_staff,
        require_shop_settings=require_perm("shop_settings"),
        get_db=get_db,
    )
    register_guide_media_pages(
        app, require_admin=require_admin, require_shop_settings=require_perm("shop_settings"), get_db=get_db
    )
    from app.api.miniapp_brand_pages import register_miniapp_brand_pages

    register_miniapp_brand_pages(
        app, require_admin=require_admin, require_shop_settings=require_perm("shop_settings"), get_db=get_db
    )
    from app.api.loyalty_pages import register_loyalty_pages

    register_loyalty_pages(
        app,
        render=render,
        require_perm=require_perm,
        require_admin=require_admin,
        get_db=get_db,
    )
    from app.api.message_variables_pages import register_message_variables_pages

    register_message_variables_pages(
        app,
        render=render,
        require_perm=require_perm,
        require_admin=require_admin,
        get_db=get_db,
    )
    from app.api.webhook_watch_pages import register_webhook_watch_pages

    register_webhook_watch_pages(app, require_admin=require_admin)
    from app.api.faq_pages import register_faq_pages

    register_faq_pages(app, render=render, require_perm=require_perm, get_db=get_db)
    from app.api.receipt_reason_pages import register_receipt_reason_pages

    register_receipt_reason_pages(app, render=render, require_perm=require_perm, get_db=get_db)
    from app.api.receipt_verifier_pages import register_receipt_verifier_pages

    register_receipt_verifier_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    from app.api.trust_pages import register_trust_pages

    register_trust_pages(app, render=render, require_perm=require_perm, get_db=get_db)
    from app.api.deposit_review_pages import register_deposit_review_pages

    register_deposit_review_pages(app, render=render, require_perm=require_perm, get_db=get_db)
    from app.api.deposit_pages import register_deposit_pages

    register_deposit_pages(app, render=render, require_perm=require_perm, get_db=get_db)
    from app.api.deposit_record_pages import register_deposit_record_pages

    register_deposit_record_pages(app, render=render, require_perm=require_perm, get_db=get_db)
    from app.api.outage_pages import register_outage_pages

    register_outage_pages(app, render=render, require_perm=require_perm, get_db=get_db)
    from app.api.backup_pages import register_backup_pages

    register_backup_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    register_account_security_pages(
        app, render=render, require_staff=require_staff, get_db=get_db, get_signer=get_signer,
        cookie_secure=_cookie_secure,
    )
    register_security_pages(
        app,
        render=render,
        require_staff=require_staff,
        get_db=get_db,
        get_signer=get_signer,
        cookie_secure=_cookie_secure,
    )
    from app.api.panel_tickets_pages import register_panel_tickets_pages

    register_panel_tickets_pages(
        app,
        render=render,
        require_staff=require_staff,
        get_db=get_db,
    )
    from app.api.miniapp_club_extras import register_miniapp_club_extras
    from app.api.miniapp_codes import register_miniapp_codes
    from app.api.miniapp_custom_plan import register_miniapp_custom_plan
    from app.api.miniapp_emergency import register_miniapp_emergency
    from app.api.miniapp_feeds import register_miniapp_feeds
    from app.api.miniapp_gifts import register_miniapp_gifts
    from app.api.miniapp_guides import register_miniapp_guides
    from app.api.miniapp_link_reset import register_miniapp_link_reset
    from app.api.miniapp_loyalty import register_miniapp_loyalty
    from app.api.miniapp_onboarding import register_miniapp_onboarding
    from app.api.miniapp_orders import register_miniapp_orders
    from app.api.miniapp_pages import register_miniapp_pages
    from app.api.miniapp_plan_change import register_miniapp_plan_change
    from app.api.miniapp_renewal import register_miniapp_renewal
    from app.api.miniapp_reseller import register_miniapp_reseller
    from app.api.miniapp_reservation import register_miniapp_reservation
    from app.api.miniapp_review import register_miniapp_review
    from app.api.miniapp_service_controls import register_miniapp_service_controls
    from app.api.miniapp_service_prefs import register_miniapp_service_prefs
    from app.api.miniapp_staff_customers import register_miniapp_staff_customers
    from app.api.miniapp_staff_desk import register_miniapp_staff_desk
    from app.api.miniapp_staff_finance import register_miniapp_staff_finance
    from app.api.miniapp_child_packages import register_miniapp_child_packages
    from app.api.miniapp_child_requests import register_miniapp_child_requests
    from app.api.miniapp_children import register_miniapp_children
    from app.api.miniapp_staff_office import register_miniapp_staff_office
    from app.api.miniapp_staff_store import register_miniapp_staff_store
    from app.api.miniapp_support import register_miniapp_support
    from app.api.miniapp_topup import register_miniapp_topup

    register_miniapp_pages(app, render=render, get_db=get_db)
    register_miniapp_feeds(app, get_db=get_db)
    register_miniapp_renewal(app, get_db=get_db)
    register_miniapp_plan_change(app, get_db=get_db)
    register_miniapp_link_reset(app, get_db=get_db)
    register_miniapp_reservation(app, get_db=get_db)
    register_miniapp_emergency(app, get_db=get_db)
    register_miniapp_topup(app, get_db=get_db)
    register_miniapp_support(app, get_db=get_db)
    register_miniapp_codes(app, get_db=get_db)
    register_miniapp_custom_plan(app, get_db=get_db)
    register_miniapp_guides(app, get_db=get_db)
    register_miniapp_loyalty(app, get_db=get_db)
    register_miniapp_club_extras(app, get_db=get_db)
    register_miniapp_gifts(app, get_db=get_db)
    register_miniapp_reseller(app, get_db=get_db)
    register_miniapp_review(app, get_db=get_db)
    register_miniapp_staff_desk(app, get_db=get_db)
    register_miniapp_staff_customers(app, get_db=get_db)
    register_miniapp_staff_finance(app, get_db=get_db)
    register_miniapp_staff_office(app, get_db=get_db)
    register_miniapp_children(app, get_db=get_db)
    register_miniapp_child_packages(app, get_db=get_db)
    register_miniapp_child_requests(app, get_db=get_db)
    register_miniapp_staff_store(app, get_db=get_db)
    register_miniapp_onboarding(app, get_db=get_db)
    register_miniapp_orders(app, get_db=get_db)
    register_miniapp_service_prefs(app, get_db=get_db)
    register_miniapp_service_controls(app, get_db=get_db)
    from app.api.customer_features import register_customer_features

    register_customer_features(app, render=render, require_staff=require_staff, get_db=get_db)
    register_campaign_optout_pages(app, require_staff=require_staff, get_db=get_db)
    from app.api.automation_review_pages import register_automation_review_pages
    from app.api.broadcast_queue_pages import register_broadcast_queue_pages, register_platform_broadcast_pages
    from app.api.payment_void_pages import register_payment_void_pages

    register_automation_review_pages(app, require_staff=require_staff, get_db=get_db)
    register_payment_void_pages(app, require_staff=require_staff, get_db=get_db)
    register_broadcast_queue_pages(app, require_admin=require_admin, get_db=get_db)
    register_platform_broadcast_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    from app.api.message_button_pages import register_message_button_pages
    from app.api.message_text_pages import register_message_text_pages
    from app.api.shop_broadcast_pages import register_shop_broadcast_pages

    register_shop_broadcast_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_message_button_pages(app, require_staff=require_staff, get_db=get_db)
    register_message_text_pages(app, require_staff=require_staff, get_db=get_db)
    from app.api.channel_routes import register_channel_pages

    register_channel_pages(app, render=render, require_admin=require_admin, require_staff=require_staff, get_db=get_db)
    register_gift_code_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_catalog_discounts(app, render=render, require_staff=require_staff, get_db=get_db)
    register_random_discounts(app, render=render, require_staff=require_staff, get_db=get_db)
    register_funnel_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_panel_search_pages(app, require_staff=require_staff, get_db=get_db)
    register_marketing_pages(app, render=render, require_staff=require_staff)
    register_nav_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_tools_pages(
        app, render=render, require_staff=require_staff, require_admin=require_admin, get_db=get_db
    )
    register_maintenance_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    register_proxy_pages(app, render=render, require_admin=require_admin)
    register_assistant_chat_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    register_assistant_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    register_order_purge_pages(app, require_staff=require_staff, get_db=get_db)
    register_cleanup_settings_pages(app, require_staff=require_staff, get_db=get_db)
    register_staff_audit_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_service_cleanup_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_shop_wallet_pages(app, require_staff=require_staff, get_db=get_db)
    register_pg_panel_access_pages(app, require_admin=require_admin, get_db=get_db)
    register_payg_charge_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    register_shop_credit_pages(app, require_admin=require_admin, get_db=get_db)
    register_shop_payg_price_pages(app, require_admin=require_admin, get_db=get_db)
    register_owner_package_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    register_cashback_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_referral_gift_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_discount_rule_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_reseller_finance_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_billing_report_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    register_payg_usage_pages(app, render=render, require_admin=require_admin, require_staff=require_staff, get_db=get_db)
    register_package_change_pages(app, render=render, require_admin=require_admin, get_db=get_db)
    register_ticket_canned_pages(app, require_staff=require_staff, get_db=get_db)
    register_finance_export_pages(app, require_staff=require_staff, get_db=get_db)
    register_emergency_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_reservation_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_child_package_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_child_request_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_sub_representative_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_representative_role_pages(app, require_admin=require_admin, get_db=get_db)
    register_shop_points_pages(app, require_staff=require_staff, get_db=get_db)
    register_shop_customer_block_pages(app, require_staff=require_staff, get_db=get_db)
    register_account_hold_pages(app, require_staff=require_staff, get_db=get_db)
    register_service_hold_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_restore_review_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_trial_users_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_trial_reset_pages(app, render=render, require_staff=require_staff, get_db=get_db)
    register_panel_brand_pages(app, require_staff=require_staff, get_db=get_db)
    register_login_brand(app, session_factory=SessionLocal)
    register_home_shortcuts(app, require_staff=require_staff, get_db=get_db, render=render)
    register_mobile_bar_settings(app, require_admin=require_admin, get_db=get_db)
    register_service_import_pages(app, require_staff=require_staff, get_db=get_db)
    register_service_import_assign_pages(app, require_staff=require_staff, get_db=get_db)
    register_entry_approval_pages(app, require_staff=require_staff, get_db=get_db)
    register_connection_status_pages(app, render=render, require_staff=require_staff, get_db=get_db)

    @app.get("/settings/ssl/progress")
    async def ssl_progress(staff: dict = Depends(require_admin)):
        from fastapi.responses import JSONResponse

        from app.services.ssl_certs import read_progress

        return JSONResponse(read_progress())

    @app.get("/health")
    async def health():
        from fastapi.responses import JSONResponse

        # Public probe — CORS allows HTTPS health check from HTTP settings during SSL restart
        return JSONResponse(
            {"ok": True},
            headers={"Access-Control-Allow-Origin": "*"},
        )

    @app.get("/help")
    async def help_docs_redirect():
        return RedirectResponse("/help/", status_code=307)

    @app.get("/health/detail")
    async def health_detail(staff: dict = Depends(require_admin)):
        from app.runtime import BOOT_AT, BOOT_ID, PID
        from app.services.updates import local_version

        creds = load_web_admin()
        settings = get_settings()
        webhook_base = normalize_webhook_base_url(settings.webhook_url)
        webhook_path = normalize_webhook_path(settings.webhook_path)
        return {
            "ok": True,
            "web_panel": True,
            "admin_user_configured": bool(creds.get("username") and creds.get("password")),
            "setup_complete": is_setup_complete(),
            "version": local_version(),
            "boot_id": BOOT_ID,
            "boot_at": BOOT_AT,
            "pid": PID,
            "staff": staff.get("username"),
            "bot_update_mode": "webhook" if webhook_base else "polling",
            "webhook_url": webhook_base,
            "webhook_path": webhook_path,
            "webhook_full_url": (webhook_base + webhook_path) if webhook_base else "",
        }

    @app.get("/manifest.webmanifest")
    async def pwa_manifest(theme: str = "dark", session: AsyncSession = Depends(get_db)):
        from fastapi.responses import JSONResponse

        from app.services.pwa import build_manifest, load_pwa_settings

        cfg = await load_pwa_settings(session)
        resp = JSONResponse(build_manifest(cfg, theme), media_type="application/manifest+json")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/sw.js")
    async def pwa_service_worker():
        from fastapi.responses import Response

        from app.services.pwa import service_worker_js

        return Response(
            service_worker_js(),
            media_type="application/javascript; charset=utf-8",
            headers={
                "Cache-Control": "no-cache",
                "Service-Worker-Allowed": "/",
            },
        )

    @app.get("/pwa/icon/{size}")
    async def pwa_icon(size: int, request: Request):
        from fastapi.responses import Response

        from app.services.pwa import icon_bytes

        if size not in (180, 192, 512):
            raise HTTPException(status_code=404)
        maskable = request.query_params.get("maskable") in {"1", "true", "yes"} and size == 512
        data = icon_bytes(size, maskable=maskable)
        if not data:
            raise HTTPException(status_code=404)
        return Response(
            data,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    _setup_page = register_setup_pages(app, render=render)
    register_setup_restore_pages(app, render=render)
    register_setup_migration_pages(app, render=render, cookie_secure=_cookie_secure)

    @app.get("/", response_class=HTMLResponse)
    async def root(request: Request):
        """Single entry URL: first-run → setup wizard, otherwise login/dashboard."""
        if not is_setup_complete():
            step = 0
            try:
                step = int(request.query_params.get("step") or "0")
            except ValueError:
                step = 0
            show_done = step >= 4
            return await _setup_page(request, step=step if step < 4 else 4, show_done=show_done)
        user = get_session_user(request)
        if not user:
            return RedirectResponse("/login", status_code=303)
        if user.get("role") == "admin":
            return RedirectResponse("/home", status_code=303)
        if user.get("role") in {"pg_staff", "principal"}:
            # Legacy pg_staff / Level-1 Principal → PG home
            return RedirectResponse("/pg", status_code=303)
        # Reseller / sub-admin → web dashboard (bot + PG summaries)
        return RedirectResponse("/home", status_code=303)

    login_finisher = LoginFinisher(
        render=render, get_signer=get_signer, cookie_secure=_cookie_secure, redirect=_panel_redirect
    )

    register_login_pages(app, render=render, get_db=get_db, get_session_user=get_session_user, login_finisher=login_finisher, panel_redirect=_panel_redirect)

    register_login_step_pages(app, finisher=login_finisher, get_db=get_db, get_session_user=get_session_user)

    register_plan_pages(
        app, render=render, redirect_msg=_redirect_msg, require_perm=require_perm, get_db=get_db
    )
    register_category_sales_pages(app, require_perm=require_perm, get_db=get_db)
    register_custom_plan_pages(app, render=render, require_perm=require_perm, get_db=get_db)


    register_order_review_pages(app, get_db=get_db, redirect_msg=_redirect_msg, require_perm=require_perm)

    register_user_list_pages(
        app, get_db=get_db, redirect_msg=_redirect_msg, render=render, require_admin=require_admin, require_perm=require_perm
    )

    register_update_routes(app, require_admin=require_admin)

    register_support_settings_pages(app, get_db=get_db, require_admin=require_admin)
    register_notify_bot_pages(app, get_db=get_db, require_admin=require_admin)

    register_platform_settings_pages(app, render=render, get_db=get_db, require_admin=require_admin)

    register_old_links_settings(app, get_db=get_db, require_admin=require_admin)
    register_old_link_routes(app, get_db=get_db)

    # Outermost, so no other middleware ever sees a compressed body.
    from starlette.middleware.gzip import GZipMiddleware

    app.add_middleware(PanelConnectionMiddleware)
    app.add_middleware(KeepPlaceMiddleware)
    # Level 6, not the default 9: measured on panel.css (367 KB) 7 ms instead of 14 ms of CPU per
    # response for 71.0 KB instead of 70.3 KB; panel.js 4 ms instead of 12.5 ms for the same size.
    app.add_middleware(GZipMiddleware, minimum_size=400, compresslevel=6)
    return app
