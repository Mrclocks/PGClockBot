"""PasarGuard nodes and the read-only list of inbounds."""

from __future__ import annotations

import logging

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.pg_page_common import _load_failure, _pg_ctx, _q, _staff_pg
from app.services.pasarguard import (
    PasarGuardError,
)
from app.services.pg_access import (
    staff_pg_action,
)
from app.services.pg_inbound_list import load_inbounds
from app.services.pg_node_form import node_create_payload
from app.services.redact import user_safe_error

logger = logging.getLogger(__name__)


def register_pg_node_pages(app: FastAPI, *, render, require_pg_perm, get_db) -> None:  # noqa: C901 - moved unchanged; simplifying it is separate work
    # ---- nodes / inbounds / admins ----
    @app.get("/pg/nodes", response_class=HTMLResponse)
    async def pg_nodes(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.pg_read import staff_pg_read_client

        err = request.query_params.get("err")
        load_err = ""
        ok = request.query_params.get("ok")
        nodes = []
        try:
            from app.services.node_traffic import enrich_nodes_with_traffic

            pg = await staff_pg_read_client(session, staff)
            nodes_raw = await pg.get_nodes()
            if not isinstance(nodes_raw, list):
                nodes_raw = []
            realtime = None
            try:
                realtime = await pg.get_nodes_realtime()
            except Exception:
                realtime = None
            nodes = enrich_nodes_with_traffic(nodes_raw, realtime)
        except Exception as e:
            load_err = _load_failure(e)
        node_acts = (staff.get("pg_actions") or {}).get("nodes") or {}
        return render(
            request,
            "pg_nodes.html",
            _pg_ctx(
                staff,
                nodes=nodes,
                flash_err=err or (load_err if nodes else None),
                load_err=load_err,
                flash_ok=ok,
                can_reconnect=bool(node_acts.get("reconnect") or staff_pg_action(staff, "nodes", "reconnect")),
                can_create=bool(node_acts.get("create") or staff_pg_action(staff, "nodes", "create")),
                can_see_usage=staff_pg_action(staff, "nodes", "stats"),
                can_update=bool(node_acts.get("update") or staff_pg_action(staff, "nodes", "update")),
                can_delete=bool(node_acts.get("delete") or staff_pg_action(staff, "nodes", "delete")),
                active="pg_nodes",
            ),
        )

    @app.post("/pg/nodes/{node_id}/reconnect")
    async def pg_node_reconnect(
        node_id: int,
        staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "nodes", "reconnect"):
            return RedirectResponse(
                f"/pg/nodes?err={_q('اجازه اتصال مجدد ندارید. علت: نقش پاسارگارد این عمل را ندارد. راه حل: نقش ادمین را در پاسارگارد بررسی کنید.')}",
                status_code=303,
            )
        try:
            pg, _as_owner = await _staff_pg(session, staff)
            from app.services.pg_object_scope import assert_owned_node

            if await assert_owned_node(pg, staff, node_id) is None:
                return RedirectResponse(
                    f"/pg/nodes?err={_q('نود خارج از دسترسی شماست')}", status_code=303
                )
            await pg.reconnect_node(node_id)
        except Exception as e:
            msg = e.user_message(fallback=str(e)) if isinstance(e, PasarGuardError) else str(e)
            return RedirectResponse(
                f"/pg/nodes?err={_q(f'اتصال مجدد ناموفق: {msg}. علت محتمل: نود آفلاین یا API نود. راه حل: وضعیت نود را در پاسارگارد بررسی کنید.')}",
                status_code=303,
            )
        return RedirectResponse(f"/pg/nodes?ok={_q('درخواست اتصال مجدد ارسال شد')}", status_code=303)

    @app.post("/pg/nodes/reconnect-all")
    async def pg_nodes_reconnect_all(
        staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "nodes", "reconnect"):
            return RedirectResponse(f"/pg/nodes?err={_q('اجازه اتصال مجدد ندارید')}", status_code=303)
        try:
            pg, _ = await _staff_pg(session, staff)
            await pg.reconnect_all_nodes()
        except Exception as e:
            msg = e.user_message(fallback=str(e)) if isinstance(e, PasarGuardError) else str(e)
            return RedirectResponse(f"/pg/nodes?err={_q(msg)}", status_code=303)
        return RedirectResponse(f"/pg/nodes?ok={_q('اتصال مجدد همه نودها ارسال شد')}", status_code=303)

    @app.post("/pg/nodes/{node_id}/reset")
    async def pg_node_reset(
        node_id: int,
        staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "nodes", "update"):
            return RedirectResponse(f"/pg/nodes?err={_q('اجازه ریست مصرف نود ندارید')}", status_code=303)
        try:
            pg, _ = await _staff_pg(session, staff)
            from app.services.pg_object_scope import assert_owned_node

            if await assert_owned_node(pg, staff, node_id) is None:
                return RedirectResponse(
                    f"/pg/nodes?err={_q('نود خارج از دسترسی شماست')}", status_code=303
                )
            await pg.reset_node(node_id)
        except Exception as e:
            msg = e.user_message(fallback=str(e)) if isinstance(e, PasarGuardError) else str(e)
            return RedirectResponse(f"/pg/nodes?err={_q(msg)}", status_code=303)
        return RedirectResponse(f"/pg/nodes?ok={_q('مصرف نود ریست شد')}", status_code=303)

    @app.post("/pg/nodes/{node_id}/sync")
    async def pg_node_sync(
        node_id: int,
        staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "nodes", "update"):
            return RedirectResponse(f"/pg/nodes?err={_q('اجازه همگام‌سازی نود ندارید')}", status_code=303)
        try:
            pg, _ = await _staff_pg(session, staff)
            from app.services.pg_object_scope import assert_owned_node

            if await assert_owned_node(pg, staff, node_id) is None:
                return RedirectResponse(
                    f"/pg/nodes?err={_q('نود خارج از دسترسی شماست')}", status_code=303
                )
            await pg.sync_node(node_id)
        except Exception as e:
            msg = e.user_message(fallback=str(e)) if isinstance(e, PasarGuardError) else str(e)
            return RedirectResponse(f"/pg/nodes?err={_q(msg)}", status_code=303)
        return RedirectResponse(f"/pg/nodes?ok={_q('همگام‌سازی نود انجام شد')}", status_code=303)

    @app.post("/pg/nodes/{node_id}/toggle")
    async def pg_node_toggle(
        node_id: int,
        staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "nodes", "update"):
            return RedirectResponse(f"/pg/nodes?err={_q('اجازه تغییر وضعیت نود ندارید')}", status_code=303)
        try:
            pg, _ = await _staff_pg(session, staff)
            from app.services.pg_object_scope import assert_owned_node

            node = await assert_owned_node(pg, staff, node_id)
            if node is None:
                return RedirectResponse(
                    f"/pg/nodes?err={_q('نود خارج از دسترسی شماست')}", status_code=303
                )
            st = str(node.get("status") or "").lower()
            # Toggle disabled ↔ connected (PasarGuard uses status enum)
            new_status = "connected" if st in {"disabled", "error", "limited"} else "disabled"
            await pg.modify_node(node_id, {"status": new_status})
        except Exception as e:
            msg = e.user_message(fallback=str(e)) if isinstance(e, PasarGuardError) else str(e)
            return RedirectResponse(f"/pg/nodes?err={_q(msg)}", status_code=303)
        return RedirectResponse(f"/pg/nodes?ok={_q('وضعیت نود تغییر کرد')}", status_code=303)

    @app.post("/pg/nodes/{node_id}/delete")
    async def pg_node_delete(
        node_id: int,
        staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "nodes", "delete"):
            return RedirectResponse(f"/pg/nodes?err={_q('اجازه حذف نود ندارید')}", status_code=303)
        try:
            pg, _ = await _staff_pg(session, staff)
            from app.services.pg_object_scope import assert_owned_node

            if await assert_owned_node(pg, staff, node_id) is None:
                return RedirectResponse(
                    f"/pg/nodes?err={_q('نود خارج از دسترسی شماست')}", status_code=303
                )
            await pg.delete_node(node_id)
        except Exception as e:
            msg = e.user_message(fallback=str(e)) if isinstance(e, PasarGuardError) else str(e)
            return RedirectResponse(f"/pg/nodes?err={_q(msg)}", status_code=303)
        return RedirectResponse(f"/pg/nodes?ok={_q('نود حذف شد')}", status_code=303)

    @app.post("/pg/nodes")
    async def pg_nodes_create(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "nodes", "create"):
            return RedirectResponse(f"/pg/nodes?err={_q('اجازه ساخت نود ندارید')}", status_code=303)
        form = await request.form()
        try:
            payload = node_create_payload(form)
        except ValueError as exc:
            return RedirectResponse(f"/pg/nodes?err={_q(str(exc))}", status_code=303)
        try:
            pg, _ = await _staff_pg(session, staff)
            await pg.create_node(payload)
        except Exception as e:
            msg = e.user_message(fallback=str(e)) if isinstance(e, PasarGuardError) else str(e)
            return RedirectResponse(
                f"/pg/nodes?err={_q(f'ساخت نود ناموفق: {msg}. علت محتمل: فیلدهای الزامی ناقص (api_key/گواهی). راه حل: مقادیر را از پنل پاسارگارد کپی کنید.')}",
                status_code=303,
            )
        return RedirectResponse(f"/pg/nodes?ok={_q('نود ساخته شد')}", status_code=303)

    @app.get("/pg/inbounds", response_class=HTMLResponse)
    async def pg_inbounds(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_inbounds")),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.pg_read import PgReadDenied, staff_pg_read_client

        err = request.query_params.get("err")
        load_err = ""
        inbounds = []
        try:
            pg = await staff_pg_read_client(session, staff)
            inbounds = await load_inbounds(pg)
        except PgReadDenied as e:
            load_err = e.message
        except Exception as e:
            logger.warning("pg inbounds page failed", exc_info=True)
            load_err = user_safe_error(e, fallback="خطا در خواندن اینباندها")
        return render(
            request,
            "pg_inbounds.html",
            _pg_ctx(staff, inbounds=inbounds, flash_err=err, load_err=load_err, active="pg_inbounds"),
        )
