from __future__ import annotations

"""PasarGuard manager pages — admin + reseller (permission-gated)."""

import asyncio
import logging

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.pg_admin_pages import register_pg_admin_pages
from app.api.pg_catalog_pages import register_pg_catalog_pages
from app.api.pg_node_pages import register_pg_node_pages
from app.api.pg_page_common import _is_admin, _pg_ctx
from app.api.pg_user_pages import register_pg_user_pages
from app.services.pasarguard import (
    get_pg,
)
from app.services.pg_access import (
    admins_page_hint,
)
from app.services.pg_overview_view import overview_view, owner_user_counts
from app.services.link_errors import PASARGUARD_ERRORS, LinkFault, pasarguard_error_text
from app.services.pg_read_cache import DASHBOARD_COUNT_MAX_AGE_SEC, NODE_LIST_MAX_AGE_SEC

logger = logging.getLogger(__name__)


def _is_pg_owner_principal(staff: dict) -> bool:
    """True PasarGuard owner (Hybrid) — not merely web Owner session."""
    return bool(staff.get("pg_is_owner"))


def register_pg_pages(
    app,
    *,
    render,
    require_pg_perm,
    get_db,
):
    def _wants_full_pg_widgets(request: Request) -> bool:
        return (request.query_params.get("full") or "").strip() == "1"

    async def _pg_chrome_context(request: Request, staff: dict, session: AsyncSession) -> dict:
        """Local/fast chrome after authz — ticket alert, remediation, open URL."""
        ticket_alert = None
        if not _is_admin(staff) and staff.get("role") in {"reseller", "pg_staff", "principal"}:
            from app.api.panel_tickets_pages import panel_ticket_dashboard_alert

            ticket_alert = await panel_ticket_dashboard_alert(
                session,
                staff,
                unread=getattr(request.state, "panel_tickets_unread", None),
            )

        staff_remediation = None
        if staff.get("role") == "pg_staff":
            from app.services.pg_staff_access import (
                access_by_web_username,
                staff_remediation_flags,
                staff_username_aligned,
            )

            login_u = (staff.get("username") or "").strip()
            staff_row = await access_by_web_username(session, login_u) if login_u else None
            if staff_row is not None:
                flags = staff_remediation_flags(staff_row)
                if flags["needs_remediation"]:
                    staff_remediation = {
                        **flags,
                        "can_self_serve": staff_username_aligned(staff_row),
                        "web_username": staff_row.web_username,
                        "pg_username": staff_row.pg_username,
                    }

        from app.services.action_center import resolve_pg_open_url

        pg_external_url = await resolve_pg_open_url(
            session, is_admin=_is_pg_owner_principal(staff)
        )
        return {
            "ticket_alert": ticket_alert,
            "staff_remediation": staff_remediation,
            "pg_external_url": pg_external_url or None,
            "admins_hint": admins_page_hint(staff),
        }

    async def _pg_display_widgets(staff: dict, session: AsyncSession) -> dict:
        """Decorative PG overview data — never used for allow/deny."""
        from app.services.pg_overview import build_reseller_pg_overview

        err = None
        silent_fault = LinkFault.UNKNOWN  # why the owner's figures are missing when nothing was raised
        system_stats: dict | None = None
        nodes: list = []
        nodes_overview = None
        # None is «not known»: an outage must not read as an empty panel.
        counts: dict[str, int | None] = dict.fromkeys(("admins", "groups", "hosts", "nodes", "users"))
        reseller_overview = None
        host_gauges = None

        async def _load():
            nonlocal err, system_stats, nodes, nodes_overview, counts
            nonlocal reseller_overview, host_gauges
            if _is_pg_owner_principal(staff):
                from app.services.host_gauges import gauges_from_pg_system_stats
                from app.services.node_traffic import build_nodes_overview

                pg = get_pg()
                # Admin/group/host lists only feed the count tiles here. During an
                # outage the tiles show the last good answer, flagged by the notice;
                # live rates have no meaningful saved value.
                raw, nodes_raw, admins, groups, hosts, realtime = await asyncio.gather(
                    pg.get_system_stats(last_good_ok=True),
                    pg.get_nodes(last_good_ok=True),
                    pg.get_admins_simple(cache_max_age=DASHBOARD_COUNT_MAX_AGE_SEC, last_good_ok=True),
                    pg.get_groups_simple(cache_max_age=DASHBOARD_COUNT_MAX_AGE_SEC, last_good_ok=True),
                    pg.get_hosts(cache_max_age=DASHBOARD_COUNT_MAX_AGE_SEC, last_good_ok=True),
                    pg.get_nodes_realtime(),
                    return_exceptions=True,
                )
                if isinstance(raw, dict):
                    host_gauges = gauges_from_pg_system_stats(raw)
                    system_stats = raw
                    counts["users"] = owner_user_counts(raw).total
                elif isinstance(raw, Exception):
                    logger.warning("pg system stats failed", exc_info=raw)
                    err = pasarguard_error_text(raw)
                nodes = nodes_raw if isinstance(nodes_raw, list) else []
                rt = realtime if not isinstance(realtime, Exception) else None
                try:
                    nodes_overview = build_nodes_overview(nodes, rt)
                    nodes = nodes_overview.get("nodes") or []
                except Exception:
                    nodes_overview = build_nodes_overview(nodes, None)
                    nodes = nodes_overview.get("nodes") or []
                fetched = {"nodes": nodes_raw, "admins": admins, "groups": groups, "hosts": hosts}
                counts.update({key: len(rows) for key, rows in fetched.items() if isinstance(rows, list)})
            else:
                reseller_overview = await build_reseller_pg_overview(staff, session=session)

        try:
            await asyncio.wait_for(_load(), timeout=3.0)
        except asyncio.TimeoutError:
            logger.info("pg display widgets timed out after 3.0s — serving partial data")
            silent_fault = LinkFault.TIMEOUT
        except Exception as exc:
            logger.warning("pg display widgets failed", exc_info=True)
            err = pasarguard_error_text(exc)

        owner = _is_pg_owner_principal(staff)
        if owner and system_stats is None:
            err = err or PASARGUARD_ERRORS[silent_fault]
        return {
            "err": err,
            "view": overview_view(
                owner=owner,
                system_stats=system_stats,
                user_stats=(reseller_overview or {}).get("user_stats"),
                nodes=(nodes_overview or {}).get("nodes") if owner else [],
            ),
            "nodes": nodes if owner else [],
            "nodes_overview": nodes_overview,
            "counts": counts,
            "reseller_overview": reseller_overview,
            "host_gauges": host_gauges,
        }

    @app.get("/pg", response_class=HTMLResponse)
    async def pg_home(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_overview")),
        session: AsyncSession = Depends(get_db),
    ):
        """Authz via require_pg_perm before any HTML.

        Default: fast chrome shell, then /pg/body fills decorative widgets.
        ``?full=1`` keeps classic single-response behavior.
        Live-metrics script stays in the shell and re-queries DOM after swap.
        """
        from app.services.panel_timing import mark

        mark(request, "handler")
        chrome = await _pg_chrome_context(request, staff, session)
        want_full = _wants_full_pg_widgets(request)

        if not want_full:
            mark(request, "page_data")
            ctx = _pg_ctx(
                staff,
                view=None,
                nodes=[],
                counts=dict.fromkeys(("admins", "groups", "hosts", "nodes", "users")),
                reseller_overview=None,
                flash_err=None,
                active="pg",
                host_gauges=None,
                nodes_overview=None,
                **chrome,
            )
            ctx["widgets_deferred"] = True
            ctx["widgets_body_url"] = "/pg/body"
            return render(request, "pg_home.html", ctx)

        widgets = await _pg_display_widgets(staff, session)
        mark(request, "page_data")
        ctx = _pg_ctx(
            staff,
            view=widgets["view"],
            nodes=widgets["nodes"],
            counts=widgets["counts"],
            reseller_overview=widgets["reseller_overview"],
            flash_err=widgets["err"],
            active="pg",
            host_gauges=widgets["host_gauges"],
            nodes_overview=widgets["nodes_overview"],
            **chrome,
        )
        ctx["widgets_deferred"] = False
        return render(request, "pg_home.html", ctx)

    @app.get("/pg/body", response_class=HTMLResponse)
    async def pg_home_body(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_overview")),
        session: AsyncSession = Depends(get_db),
    ):
        """Widget HTML only — re-runs the same require_pg_perm as /pg.

        Skips ticket/remediation chrome (already in the shell); only needs
        ``pg_external_url`` for the open-PasarGuard link inside the dash body.
        """
        from app.services.action_center import resolve_pg_open_url
        from app.services.panel_timing import mark

        mark(request, "handler")
        widgets = await _pg_display_widgets(staff, session)
        pg_external_url = await resolve_pg_open_url(
            session, is_admin=_is_pg_owner_principal(staff)
        )
        mark(request, "page_data")
        ctx = _pg_ctx(
            staff,
            view=widgets["view"],
            nodes=widgets["nodes"],
            counts=widgets["counts"],
            reseller_overview=widgets["reseller_overview"],
            flash_err=widgets["err"],
            active="pg",
            host_gauges=widgets["host_gauges"],
            nodes_overview=widgets["nodes_overview"],
            ticket_alert=None,
            staff_remediation=None,
            pg_external_url=pg_external_url or None,
        )
        ctx["widgets_deferred"] = False
        return render(request, "_pg_dash_body.html", ctx)

    @app.get("/pg/metrics")
    async def pg_host_metrics_json(
        staff: dict = Depends(require_pg_perm("pg_overview")),
    ):
        """PG host CPU/RAM + node live rates — owner principal only (never reseller/pg_staff)."""
        from fastapi.responses import JSONResponse

        from app.services.host_gauges import empty_host_gauges, gauges_from_pg_system_stats, gauges_json
        from app.services.node_traffic import build_nodes_overview, nodes_overview_json

        if not _is_pg_owner_principal(staff):
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        pg = get_pg()
        try:
            # Polled every few seconds: CPU/RAM and live rates stay fresh, the node list may lag.
            raw, nodes_raw, realtime = await asyncio.gather(
                pg.get_system_stats(),
                pg.get_nodes(cache_max_age=NODE_LIST_MAX_AGE_SEC),
                pg.get_nodes_realtime(),
                return_exceptions=True,
            )
            host = gauges_from_pg_system_stats(raw if isinstance(raw, dict) else None)
            nodes_list = nodes_raw if isinstance(nodes_raw, list) else []
            rt = realtime if not isinstance(realtime, Exception) else None
            overview = build_nodes_overview(nodes_list, rt)
        except Exception:
            host = empty_host_gauges()
            overview = build_nodes_overview([], None)
        payload = gauges_json(host)
        payload.update(nodes_overview_json(overview))
        return JSONResponse(payload)

    register_pg_user_pages(app, render=render, require_pg_perm=require_pg_perm, get_db=get_db)

    register_pg_catalog_pages(app, render=render, require_pg_perm=require_pg_perm, get_db=get_db)

    register_pg_node_pages(app, render=render, require_pg_perm=require_pg_perm, get_db=get_db)

    register_pg_admin_pages(app, render=render, require_pg_perm=require_pg_perm, get_db=get_db)
