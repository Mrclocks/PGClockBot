"""Top-level overall dashboard (outside Bot / PasarGuard menus)."""

from __future__ import annotations

import asyncio
import logging

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import SessionLocal
from app.services.authz import authz_from_staff, can_shop
from app.services.bot_link import SHARED_TOKEN, no_token_status, shop_bot_status
from app.services.dashboard_trend import empty_trend, own_account_summary, sales_trend
from app.services.db_safe import rollback_quiet
from app.services.host_gauges import gauges_json, local_host_gauges
from app.services.home_overview import build_home_overview, reseller_shop_summary
from app.services.inbox_entries import inbox_entries
from app.services.jalali_date import today_label
from app.services.panel_inbox import EMPTY_ACTION, build_inbox_context, safe_action_center
from app.services.panel_sidebar_cache import invalidate_sidebar_counts, sidebar_cache_key
from app.services import pg_link_health
from app.services.pg_read_cache import NODE_LIST_MAX_AGE_SEC
from app.services.pg_read_resilience import circuit_status
from app.services.quick_links import quick_links_page
from app.services.shop_scope import empty_shop_stats, is_platform_admin, shop_owner_id
from app.services.home_shortcuts import (
    DEFAULT_KEYS,
    HomeShortcuts,
    arrange,
    available_shortcuts,
    load_home_shortcuts,
)
from app.services.home_subscription import load_home_subscription
from app.services.secret_box import reveal_bot_token
from app.services.setup_steps import load_setup_card

# Same freshness as the node list on this page.
PG_REACHABILITY_MAX_AGE_SEC = NODE_LIST_MAX_AGE_SEC

logger = logging.getLogger(__name__)

_EMPTY_FUNNEL = {
    "shop_open": 0,
    "plan_view": 0,
    "pay_start": 0,
    "receipt": 0,
    "delivered": 0,
}
# Probe not run — templates must show «—» / neutral, never fake «قطع».
_UNCHECKED_CONN = {"ok": None, "error": None, "version": None, "unchecked": True}


def _unchecked_overview():
    from app.services.home_overview import empty_home_overview

    ov = empty_home_overview()
    ov["bot"] = {
        "ok": None,
        "error": None,
        "username": None,
        "name": None,
        "unchecked": True,
    }
    ov["nodes"] = {
        "ok": None,
        "error": None,
        "nodes": [],
        "total": 0,
        "active": 0,
        "connected": 0,
        "warn": 0,
        "error_count": 0,
        "disabled": 0,
        "overall": "neutral",
        "unchecked": True,
    }
    ov["pg_summary"] = {
        "ok": None,
        "error": None,
        "admins": 0,
        "groups": 0,
        "hosts": 0,
        "nodes": 0,
        "users": None,
        "version": None,
        "unchecked": True,
    }
    return ov


async def _safe_funnel(session: AsyncSession, *, reseller_id: int | None):
    from app.services.db_safe import rollback_quiet
    from app.services.funnel_metrics import funnel_summary

    try:
        return await funnel_summary(session, reseller_id=reseller_id, days=7)
    except Exception:
        logger.exception("funnel_summary failed reseller_id=%s", reseller_id)
        await rollback_quiet(session)
        return dict(_EMPTY_FUNNEL)


async def _safe_periods(session: AsyncSession, *, reseller_id: int | None):
    from app.services.db_safe import rollback_quiet
    from app.services.home_overview import empty_period_stats, shop_period_stats

    try:
        return await shop_period_stats(session, reseller_id=reseller_id)
    except Exception:
        logger.exception("shop_period_stats failed reseller_id=%s", reseller_id)
        await rollback_quiet(session)
        return empty_period_stats()


async def _safe_trend(*, reseller_id: int | None):
    """Seven-day sales trend on its own session; a failure shows an empty chart, never an error page."""
    try:
        async with SessionLocal() as session:
            return await sales_trend(session, reseller_id=reseller_id, days=7)
    except Exception:
        logger.exception("sales trend failed reseller_id=%s", reseller_id)
        return empty_trend(7)


async def _safe_shortcuts(session: AsyncSession, staff: dict) -> HomeShortcuts:
    """The person's shortcuts; the default ones when their choice cannot be read."""
    try:
        return await load_home_shortcuts(session, staff)
    except SQLAlchemyError:
        logger.warning("home shortcuts load failed; showing the default ones", exc_info=True)
        await rollback_quiet(session)
        return arrange(available_shortcuts(staff), DEFAULT_KEYS)


async def _header_links(session: AsyncSession, ctx: dict, staff: dict | None) -> dict:
    """Links the dashboard offers this staff member: KPI cards, the quick links page and their own shortcuts."""
    ctx["kpi_links"] = kpi_links(staff)
    ctx["quick_links_page"] = quick_links_page(staff)
    ctx["home_shortcuts"] = await _safe_shortcuts(session, staff) if staff else None
    ctx["today_label"] = today_label()
    return ctx


def kpi_links(staff: dict | None) -> dict[str, bool]:
    """Which KPI cards may link to their page: only staff who can open that page get a link."""
    if not staff:
        return {"payments": False, "tickets": False}
    authz = authz_from_staff(staff)
    return {"payments": can_shop(authz, "payments"), "tickets": can_shop(authz, "tickets")}


async def _parallel_home_ops(*, reseller_id: int | None, funnel_enabled: bool, expire_days: int):
    """Run funnel / periods / action-center on isolated sessions (safe gather)."""
    from app.services.home_overview import empty_period_stats

    async def _funnel():
        if not funnel_enabled:
            return dict(_EMPTY_FUNNEL)
        async with SessionLocal() as s:
            return await _safe_funnel(s, reseller_id=reseller_id)

    async def _periods():
        async with SessionLocal() as s:
            return await _safe_periods(s, reseller_id=reseller_id)

    async def _action():
        async with SessionLocal() as s:
            return await safe_action_center(
                s, reseller_id=reseller_id, expire_days=expire_days
            )

    funnel, periods, action = await asyncio.gather(_funnel(), _periods(), _action())
    if not isinstance(periods, dict):
        periods = empty_period_stats()
    if not isinstance(action, dict):
        action = dict(EMPTY_ACTION)
    if not isinstance(funnel, dict):
        funnel = dict(_EMPTY_FUNNEL)
    return funnel, periods, action


def pg_reachability_max_age() -> float | None:
    """How old a system-stats read the dashboard's PasarGuard tile may reuse.

    A read from the last few seconds (another tab, the overview just before) proves the panel answered;
    older than that, or while the read circuit is paused after failures, the tile asks the panel itself
    so an outage does not show as «متصل» for a minute."""
    return None if circuit_status()["paused"] else PG_REACHABILITY_MAX_AGE_SEC


async def _safe_pg_health(*, reseller_user_id: int | None = None, session: AsyncSession | None = None):
    """Display-only PG reachability — never used for allow/deny (stats reuse: pg_reachability_max_age)."""
    from app.services.db_safe import rollback_quiet
    from app.services.panel_display_timeout import display_await
    from app.services.action_center import check_pg_connection

    async def _probe():
        try:
            return await check_pg_connection(
                reseller_user_id=reseller_user_id, session=session, stats_max_age=pg_reachability_max_age()
            )
        except Exception:
            logger.exception("pg_health failed reseller_user_id=%s", reseller_user_id)
            if session is not None:
                await rollback_quiet(session)
            # Unchecked — never paint a false «قطع» for a probe failure.
            return dict(_UNCHECKED_CONN)

    return await display_await(
        _probe(),
        fallback=dict(_UNCHECKED_CONN),
        label="pg_health",
    )


def _wants_full_widgets(request: Request) -> bool:
    """Escape hatch: ?full=1 forces classic single-response render."""
    return (request.query_params.get("full") or "").strip() == "1"


async def _staff_wallet_card(session: AsyncSession, staff: dict) -> dict | None:
    """Shop wallet for the signed-in staff BotUser, if one is linked."""
    from app.db.models import BotUser, OrgPrincipal
    from app.services.formatting import format_toman

    uid = staff.get("bot_user_id")
    if not uid:
        pid = staff.get("org_principal_id")
        if pid:
            try:
                principal = await session.get(OrgPrincipal, int(pid))
            except Exception:
                principal = None
            if principal is not None and principal.bot_user_id:
                uid = principal.bot_user_id
    if not uid and is_platform_admin(staff):
        from app.config import get_settings

        raw_ids = getattr(get_settings(), "admin_ids", None) or ()
        tids = []
        for x in raw_ids:
            try:
                tids.append(int(x))
            except (TypeError, ValueError):
                continue
        if tids:
            row = (
                await session.execute(select(BotUser).where(BotUser.telegram_id == int(tids[0])))
            ).scalar_one_or_none()
            if row is not None:
                uid = row.id
    if not uid:
        return None
    user = await session.get(BotUser, int(uid))
    if user is None:
        return None
    summary = await own_account_summary(session, int(uid))
    bal = int(summary["wallet"] or 0)
    return {
        "balance": bal,
        "balance_fa": format_toman(bal),
        "user_id": int(uid),
        "services": summary["services"],
        "nearest_expiry_days": summary["nearest_expiry_days"],
    }


async def _reseller_shop_stats(session: AsyncSession, rid: int) -> dict[str, int]:
    """Return shop aggregates shared by the web panel, Mini App and reports."""
    return await reseller_shop_summary(session, rid)


def _ops_options(ui: dict) -> tuple[bool, int]:
    """Funnel switch and action-center expiry window from the shop's settings."""
    from app.services.users import on

    funnel_enabled = on(ui.get("funnel_tracking_enabled", "1"))
    try:
        expire_days = int(ui.get("action_center_expire_days") or 3)
    except (TypeError, ValueError):
        expire_days = 3
    return funnel_enabled, expire_days


async def _safe_settings(session: AsyncSession, *, reseller_id: int | None) -> dict:
    from app.services.db_safe import rollback_quiet
    from app.services.users import get_all_settings

    try:
        ui = await get_all_settings(session, reseller_id=reseller_id)
    except Exception:
        logger.exception("home get_all_settings failed reseller_id=%s", reseller_id)
        await rollback_quiet(session)
        return {}
    return ui if isinstance(ui, dict) else {}


async def _with_inbox(session: AsyncSession, request, staff: dict, ctx: dict) -> dict:
    """The page's context with the work that waits for the viewer: the same list the bell opens, and its count.

    Customers who wait come first. A new version is left to the bar above the card, which already tells it.
    """
    from app.services.db_safe import rollback_quiet

    known = {} if ctx.get("dashboard_degraded") else {
        key: ctx[key] for key in ("action_center", "pg_limits") if key in ctx
    }
    try:
        inbox = await build_inbox_context(session, request, staff, known=known)
    except Exception:
        logger.exception("home inbox failed")
        await rollback_quiet(session)
        return {**ctx, "waiting": inbox_entries({"action_center": ctx.get("action_center")}), "inbox_count": 0}
    waiting = [entry for entry in inbox_entries(inbox) if entry.dismiss_key != "update"]
    waiting.sort(key=lambda entry: not entry.dismiss_key.startswith(("ac:", "ticket_alert")))
    return {
        **ctx, "action_center": inbox["action_center"], "waiting": waiting, "inbox_count": int(inbox["inbox_count"] or 0),
    }


async def _safe_home_overview(session: AsyncSession, *, include_nodes: bool) -> dict:
    from app.services.db_safe import rollback_quiet
    from app.services.home_overview import empty_home_overview
    from app.services.panel_display_timeout import display_await

    try:
        return await display_await(
            build_home_overview(session, include_nodes=include_nodes),
            fallback=_unchecked_overview(),
            label="home_overview",
        )
    except Exception:
        logger.exception("build_home_overview failed")
        await rollback_quiet(session)
        return empty_home_overview()


async def _safe_pg_limits(staff: dict, session: AsyncSession, *, label: str) -> dict | None:
    """The staff member's live PasarGuard limits, or None when they are not ready or not readable."""
    from app.services.db_safe import rollback_quiet
    from app.services.panel_display_timeout import display_await
    from app.services.pg_overview import build_reseller_pg_overview

    try:
        ov = await display_await(build_reseller_pg_overview(staff, session=session), fallback=None, label=label)
    except Exception:
        logger.exception("%s failed", label)
        await rollback_quiet(session)
        return None
    return ov if ov and ov.get("ready") else None


async def _pg_limits_in_own_session(staff: dict, *, label: str) -> dict | None:
    async with SessionLocal() as own:
        return await _safe_pg_limits(staff, own, label=label)


async def _shop_pg_state(staff: dict, rid: int) -> tuple[dict | None, dict]:
    """The shop's PasarGuard limits and reachability, read at the same time in their own sessions.

    A shop without its own PasarGuard login shows the platform panel's reachability, as before.
    """
    if not staff.get("pg_admin_username"):
        return None, await _safe_pg_health()

    async def health() -> dict:
        async with SessionLocal() as own:
            return await _safe_pg_health(reseller_user_id=rid, session=own)

    limits, pg_health = await asyncio.gather(
        _pg_limits_in_own_session(staff, label="reseller_home_pg_overview"), health()
    )
    return limits, pg_health


async def _owner_home_context(staff: dict, session: AsyncSession):
    """Platform admin: server and both panels."""
    from app.services.db_safe import recover_session, rollback_quiet

    await recover_session(session)
    show_pg_nodes = "pg_nodes" in (staff.get("pg_permissions") or [])
    # Settings come from a short in-process cache; everything slow below runs at the same time.
    ui = await _safe_settings(session, reseller_id=None)
    funnel_enabled, expire_days = _ops_options(ui)

    async def overview_then_health() -> tuple[dict, dict]:
        # The health probe follows the overview so it reuses the system stats the overview just read.
        overview = await _safe_home_overview(session, include_nodes=show_pg_nodes)
        return overview, await _safe_pg_health()

    async def hybrid_limits() -> dict | None:
        if staff.get("pg_is_owner") is not False:
            return None
        return await _pg_limits_in_own_session(staff, label="hybrid_home_pg_limits")

    # Only overview_then_health uses the request session; the other steps open their own.
    (overview, pg_health), (funnel, periods, action_center), trend, pg_limits = await asyncio.gather(
        overview_then_health(),
        _parallel_home_ops(reseller_id=None, funnel_enabled=funnel_enabled, expire_days=expire_days),
        _safe_trend(reseller_id=None),
        hybrid_limits(),
    )
    wallet_card = None
    try:
        wallet_card = await _staff_wallet_card(session, staff)
    except Exception:
        logger.exception("owner home account card failed")
        await rollback_quiet(session)
    return (
        "home.html",
        {
            "staff": staff,
            "overview": overview,
            "pg_health": pg_health,
            "pg_link_health": await pg_link_health.load_persisted_snapshot(session, circuit_status()),
            "setup_card": await load_setup_card(session, staff, ui, bot=overview.get("bot") or {}, pg=pg_health),
            "funnel_enabled": funnel_enabled,
            "funnel": funnel,
            "periods": periods,
            "action_center": action_center,
            "dashboard_degraded": False,
            "pg_limits": pg_limits,
            "wallet_card": wallet_card,
            "trend": trend,
            "show_pg_nodes": show_pg_nodes,
        },
    )


async def _shop_profile(session: AsyncSession, rid: int):
    from app.db.models import ResellerProfile
    from app.services.db_safe import rollback_quiet

    try:
        return (
            await session.execute(select(ResellerProfile).where(ResellerProfile.user_id == rid))
        ).scalar_one_or_none()
    except Exception:
        logger.exception("reseller home profile load failed rid=%s", rid)
        await rollback_quiet(session)
        return None


async def _shop_stats(session: AsyncSession, rid: int, *, bot_setup_needed: bool) -> dict:
    from app.services.db_safe import rollback_quiet

    if bot_setup_needed:
        return empty_shop_stats()
    try:
        return await _reseller_shop_stats(session, rid)
    except Exception:
        logger.exception("reseller home stats failed rid=%s", rid)
        await rollback_quiet(session)
        return empty_shop_stats()


async def _shop_bot_probe(profile) -> dict:
    """The shop's own bot — never the platform BOT_TOKEN."""
    from app.config import get_settings
    from app.services.home_overview import check_bot_connection
    from app.services.panel_display_timeout import display_await

    bot_token = ((reveal_bot_token(profile.bot_token) if profile else None) or "").strip()
    main_token = (get_settings().bot_token or "").strip()
    if not bot_token or (main_token and bot_token == main_token):
        return no_token_status() if not bot_token else {**no_token_status(), "error": SHARED_TOKEN}
    unchecked_bot = {"ok": None, "error": None, "username": None, "name": None, "unchecked": True}
    status = await display_await(check_bot_connection(bot_token), fallback=unchecked_bot, label="reseller_bot_probe")
    return shop_bot_status(status)


async def _shop_billing_card(session: AsyncSession, profile, rid: int) -> dict | None:
    """The PAYG wallet card of a shop that pays per use."""
    from app.services.billing import is_billing_enabled, is_payg
    from app.services.db_safe import rollback_quiet
    from app.services.formatting import format_toman

    if profile is None:
        return None
    try:
        if not (is_payg(profile) and await is_billing_enabled(session)):
            return None
        from app.services.billing import ensure_payg_shop_wallet

        _u, bal = await ensure_payg_shop_wallet(session, profile)
        await session.commit()
        return {
            "balance": int(bal),
            "balance_fa": format_toman(int(bal)),
            "mode": "payg",
            "suspended": profile.billing_suspended_at is not None,
        }
    except Exception:
        logger.exception("reseller home billing card failed rid=%s", rid)
        await rollback_quiet(session)
        return None


async def _warn_capacity(session: AsyncSession, profile, pg_limits: dict | None) -> None:
    from app.services.db_safe import rollback_quiet

    if not pg_limits:
        return
    try:
        from app.services.reseller_capacity_warn import maybe_warn_reseller_capacity

        await maybe_warn_reseller_capacity(session, profile, pg_limits)
    except Exception:
        logger.warning("reseller home capacity warning failed", exc_info=True)
        await rollback_quiet(session)


async def _shop_home_context(staff: dict, session: AsyncSession, rid: int):
    """Shop owner or sub-admin: the shop's bot and PasarGuard summaries."""
    from app.services.db_safe import recover_session
    from app.services.resellers import bot_needs_setup

    await recover_session(session)
    profile = await _shop_profile(session, rid)
    bot_setup_needed = bot_needs_setup(profile)
    ui = await _safe_settings(session, reseller_id=rid)
    funnel_enabled, expire_days = _ops_options(ui)
    # Only the shop stats use the request session; the bot probe needs none and the rest open their own.
    stats, bot, (pg_limits, pg_health), (funnel, periods, action_center), trend = await asyncio.gather(
        _shop_stats(session, rid, bot_setup_needed=bot_setup_needed),
        _shop_bot_probe(profile),
        _shop_pg_state(staff, rid),
        _parallel_home_ops(reseller_id=rid, funnel_enabled=funnel_enabled, expire_days=expire_days),
        _safe_trend(reseller_id=rid),
    )
    await _warn_capacity(session, profile, pg_limits)
    billing_card = await _shop_billing_card(session, profile, rid)
    return (
        "reseller_home.html",
        {
            "staff": staff,
            "stats": stats,
            "trend": trend,
            "pg_limits": pg_limits,
            "bot_setup_needed": bot_setup_needed,
            "bot": bot,
            "billing_card": billing_card,
            "subscription": await load_home_subscription(session, staff, profile, pg_limits),
            "pg_health": pg_health,
            "funnel_enabled": funnel_enabled,
            "funnel": funnel,
            "periods": periods,
            "action_center": action_center,
            "dashboard_degraded": False,
        },
    )


async def _home_dashboard_context(request, staff, session):
    if is_platform_admin(staff):
        return await _owner_home_context(staff, session)
    rid = shop_owner_id(staff)
    if not rid:
        if staff.get("pg_permissions"):
            return RedirectResponse("/pg", status_code=303)
        return RedirectResponse("/security", status_code=303)
    return await _shop_home_context(staff, session, int(rid))


def register_home_pages(app, *, render, require_admin, require_staff, get_db):
    def _flash_from_query(request: Request, ctx: dict) -> dict:
        out = dict(ctx)
        ok = (request.query_params.get("ok") or "").strip()
        err = (request.query_params.get("err") or "").strip()
        if ok:
            out["flash_ok"] = ok
        if err:
            out["flash_err"] = err
        return out

    def _invalidate_inbox_caches(staff: dict) -> None:
        from app.services.panel_inbox import invalidate_inbox_sidebar_cache
        from app.services.panel_sidebar_cache import (
            invalidate_sidebar_counts,
            sidebar_cache_key,
        )

        invalidate_inbox_sidebar_cache(staff)
        invalidate_sidebar_counts(sidebar_cache_key(staff))

    @app.get("/inbox", response_class=HTMLResponse)
    async def inbox_page(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.panel_inbox import build_inbox_context
        from app.services.panel_timing import mark

        mark(request, "handler")
        ctx = await build_inbox_context(session, request, staff)
        mark(request, "page_data")
        ctx["entries"] = inbox_entries(ctx)
        return render(request, "inbox.html", _flash_from_query(request, ctx))

    @app.get("/inbox/panel", response_class=HTMLResponse)
    async def inbox_panel(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        """Body of the header's action-center modal: the same items as /inbox, as rows."""
        ctx = await build_inbox_context(session, request, staff)
        # The page-level badge cache may predate this fresh build; drop it so the next page shows this count.
        invalidate_sidebar_counts(sidebar_cache_key(staff))
        entries = inbox_entries(ctx)
        response = render(
            request,
            "_inbox_modal_body.html",
            {
                "staff": staff,
                "entries": entries,
                "visible_count": len(entries),
                "hidden_count": int(ctx.get("inbox_hidden_by_dismiss") or 0),
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/inbox/dismiss")
    async def inbox_dismiss(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.inbox_dismissals import alert_counts, upsert_dismissal
        from app.services.panel_inbox import build_inbox_context

        form = await request.form()
        alert_key = str(form.get("alert_key") or "").strip()
        entity_id = str(form.get("entity_id") or "").strip()
        mode = str(form.get("mode") or "").strip()
        from app.services.table_bulk import redirect_bulk, sanitize_return_to

        return_to = sanitize_return_to(
            str(form.get("return_to") or "/inbox"), default="/inbox"
        )
        try:
            ctx = await build_inbox_context(session, request, staff)
            await upsert_dismissal(
                session,
                staff=staff,
                alert_key=alert_key,
                mode=mode,
                entity_id=entity_id,
                seen_count=alert_counts(ctx).get(alert_key, 0),
            )
        except ValueError as e:
            return redirect_bulk(return_to, err=str(e))
        _invalidate_inbox_caches(staff)
        return redirect_bulk(return_to, ok="اعلان مخفی شد")

    @app.post("/inbox/dismiss/reset")
    async def inbox_dismiss_reset(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.inbox_dismissals import clear_staff_dismissals

        form = await request.form()
        from app.services.table_bulk import redirect_bulk, sanitize_return_to

        return_to = sanitize_return_to(
            str(form.get("return_to") or "/inbox"), default="/inbox"
        )
        removed = await clear_staff_dismissals(session, staff)
        _invalidate_inbox_caches(staff)
        msg = "اعلان‌های مخفی‌شده بازنشانی شدند" if removed else "اعلان مخفی‌شده‌ای نبود"
        return redirect_bulk(return_to, ok=msg)

    async def _render_home_result(session: AsyncSession, request: Request, result, *, as_body_fragment: bool):
        if isinstance(result, RedirectResponse):
            return result
        template, ctx = result
        ctx = dict(ctx)
        await _header_links(session, ctx, ctx.get("staff"))
        # Body fragment must never re-trigger defer (no nested fetch loop).
        ctx["widgets_deferred"] = False
        if as_body_fragment:
            partial = (
                "_home_dash_body.html"
                if template == "home.html"
                else "_reseller_home_dash_body.html"
            )
            return render(request, partial, ctx)
        return render(request, template, ctx)

    @app.get("/home", response_class=HTMLResponse)
    async def home_dashboard(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        """Auth/tenant/ACL complete via require_staff before any HTML.

        Default: fast shell with unchecked display widgets, then /home/body fills in.
        ``?full=1`` keeps classic single-response behavior.
        """
        from app.services.db_safe import rollback_quiet
        from app.services.identity_chrome import resolve_staff_home
        from app.services.panel_timing import mark

        mark(request, "handler")
        dest_kind, dest_target = resolve_staff_home(staff)
        if dest_kind == "redirect":
            return RedirectResponse(dest_target, status_code=303)

        want_full = _wants_full_widgets(request)
        if not want_full:
            try:
                result = await _fast_home_shell(staff, session)
            except Exception:
                logger.exception("home fast shell failed; serving degraded shell")
                await rollback_quiet(session)
                result = _degraded_home_shell(staff)
            mark(request, "page_data")
            if isinstance(result, RedirectResponse):
                return result
            template, ctx = result
            ctx = dict(ctx)
            await _header_links(session, ctx, staff)
            ctx["widgets_deferred"] = True
            ctx["widgets_body_url"] = "/home/body"
            # Intentionally not dashboard_degraded — shell is planned, not failed.
            ctx["dashboard_degraded"] = False
            return render(request, template, _flash_from_query(request, ctx))

        try:
            result = await _home_dashboard_context(request, staff, session)
        except Exception:
            logger.exception("home_dashboard data build failed; serving degraded shell")
            await rollback_quiet(session)
            result = _degraded_home_shell(staff)
        mark(request, "page_data")
        # Render is intentionally outside the data try/except: Jinja/KeyError must
        # hit the global handler with a ref=, not paint fake connection failures.
        if isinstance(result, RedirectResponse):
            return result
        template, ctx = result
        ctx = dict(ctx)
        await _header_links(session, ctx, staff)
        ctx["widgets_deferred"] = False
        ctx = await _with_inbox(session, request, staff, ctx)
        return render(request, template, _flash_from_query(request, ctx))

    @app.get("/home/body", response_class=HTMLResponse)
    async def home_dashboard_body(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        """Widget HTML only — re-runs the same require_staff authz as /home."""
        from app.services.db_safe import rollback_quiet
        from app.services.identity_chrome import resolve_staff_home
        from app.services.panel_timing import mark

        mark(request, "handler")
        dest_kind, dest_target = resolve_staff_home(staff)
        if dest_kind == "redirect":
            return RedirectResponse(dest_target, status_code=303)

        try:
            result = await _home_dashboard_context(request, staff, session)
        except Exception:
            logger.exception("home_dashboard body build failed; serving degraded shell")
            await rollback_quiet(session)
            result = _degraded_home_shell(staff)
        if not isinstance(result, RedirectResponse):
            result = (result[0], await _with_inbox(session, request, staff, result[1]))
        mark(request, "page_data")
        return await _render_home_result(session, request, result, as_body_fragment=True)

    def _degraded_home_shell(staff: dict):
        from app.services.home_overview import empty_period_stats
        from app.services.identity_chrome import resolve_staff_home

        dest_kind, dest_target = resolve_staff_home(staff)
        if dest_kind == "redirect":
            return RedirectResponse(dest_target, status_code=303)

        periods = empty_period_stats()
        action = dict(EMPTY_ACTION)
        if dest_target == "home.html" or is_platform_admin(staff):
            return (
                "home.html",
                {
                    "staff": staff,
                    "overview": _unchecked_overview(),
                    "pg_health": dict(_UNCHECKED_CONN),
                    "funnel_enabled": False,
                    "funnel": dict(_EMPTY_FUNNEL),
                    "periods": periods,
                    "action_center": action,
                    "dashboard_degraded": True,
                    "pg_limits": None,
                    "wallet_card": None,
                },
            )
        return (
            "reseller_home.html",
            {
                "staff": staff,
                "stats": empty_shop_stats(),
                "pg_limits": None,
                "bot_setup_needed": False,
                "bot": {
                    "ok": None,
                    "error": None,
                    "username": None,
                    "name": None,
                    "unchecked": True,
                },
                "billing_card": None,
                "pg_health": dict(_UNCHECKED_CONN),
                "funnel_enabled": False,
                "funnel": dict(_EMPTY_FUNNEL),
                "periods": periods,
                "action_center": action,
                "dashboard_degraded": True,
            },
        )

    async def _fast_home_shell(staff, session):
        """Post-auth shell: local flags only — no Telegram/PG decorative probes."""
        from app.services.home_overview import empty_period_stats
        from app.services.identity_chrome import resolve_staff_home

        dest_kind, dest_target = resolve_staff_home(staff)
        if dest_kind == "redirect":
            return RedirectResponse(dest_target, status_code=303)

        periods = empty_period_stats()
        action = dict(EMPTY_ACTION)
        if dest_target == "home.html" or is_platform_admin(staff):
            show_pg_nodes = "pg_nodes" in (staff.get("pg_permissions") or [])
            return (
                "home.html",
                {
                    "staff": staff,
                    "overview": _unchecked_overview(),
                    "pg_health": dict(_UNCHECKED_CONN),
                    "funnel_enabled": False,
                    "funnel": dict(_EMPTY_FUNNEL),
                    "periods": periods,
                    "action_center": action,
                    "dashboard_degraded": False,
                    "pg_limits": None,
                    "wallet_card": None,
                    "show_pg_nodes": show_pg_nodes,
                },
            )

        rid = shop_owner_id(staff)
        if not rid:
            if staff.get("pg_permissions"):
                return RedirectResponse("/pg", status_code=303)
            return RedirectResponse("/security", status_code=303)

        from app.db.models import ResellerProfile
        from app.services.db_safe import recover_session, rollback_quiet
        from app.services.resellers import bot_needs_setup

        await recover_session(session)
        try:
            profile = (
                await session.execute(
                    select(ResellerProfile).where(ResellerProfile.user_id == int(rid))
                )
            ).scalar_one_or_none()
        except Exception:
            logger.exception("reseller home shell profile load failed rid=%s", rid)
            await rollback_quiet(session)
            profile = None

        return (
            "reseller_home.html",
            {
                "staff": staff,
                "stats": empty_shop_stats(),
                "pg_limits": None,
                "bot_setup_needed": bot_needs_setup(profile),
                "bot": {
                    "ok": None,
                    "error": None,
                    "username": None,
                    "name": None,
                    "unchecked": True,
                },
                "billing_card": None,
                "pg_health": dict(_UNCHECKED_CONN),
                "funnel_enabled": False,
                "funnel": dict(_EMPTY_FUNNEL),
                "periods": periods,
                "action_center": action,
                "dashboard_degraded": False,
            },
        )

    @app.get("/home/metrics")
    async def home_metrics_json(staff: dict = Depends(require_admin)):
        """Kept for older clients; gauges now live on bot overview (/dashboard/metrics)."""
        host = await asyncio.to_thread(local_host_gauges, wait_cpu=0.0)
        if host.get("cpu_percent") is None:
            host = await asyncio.to_thread(local_host_gauges, wait_cpu=0.12)
        return JSONResponse(gauges_json(host))
