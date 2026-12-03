"""«مالی» › «خروجی اکسل»: download one finance dataset of the caller's own shop as CSV or Excel."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.authz import authz_from_staff, can_shop
from app.services.finance_export import (
    DATASETS,
    DISPLAY_ZONE,
    MAX_RANGE_DAYS,
    ExportRequest,
    csv_bytes,
    export_rows,
    parse_export_request,
    typed_row,
    xlsx_bytes,
)
from app.services.shop_scope import is_platform_admin, shop_owner_id
from app.services.staff_audit import actor_from_staff, add_staff_action

logger = logging.getLogger(__name__)

EXPORT_PATH = "/finance/export"
EXPORT_PERM = "finance_export"
FINANCE_PAGE = "/finance"
DEFAULT_DAYS = 30
MEDIA_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def export_scope(staff: dict) -> int | None:
    """The shop the caller exports (``None`` = the platform); raises ``PermissionError``."""
    if is_platform_admin(staff):
        return None
    if not can_shop(authz_from_staff(staff), EXPORT_PERM):
        raise PermissionError("دسترسی خروجی مالی ندارید")
    shop_id = shop_owner_id(staff)
    if not shop_id:
        raise PermissionError("محدودهٔ فروشگاه مشخص نیست")
    return int(shop_id)


def can_export(staff: dict) -> bool:
    try:
        export_scope(staff)
    except PermissionError:
        return False
    return True


def export_context(staff: dict, *, open_modal: bool, today: date | None = None) -> dict:
    """What the finance page's «خروجی اکسل» modal needs: the datasets this caller may export."""
    if not can_export(staff):
        return {"export_datasets": [], "open_export": False}
    authz = authz_from_staff(staff)
    today = today or datetime.now(DISPLAY_ZONE).date()
    datasets = [(d.key, d.label) for d in DATASETS.values() if can_shop(authz, d.perm)]
    return {
        "export_datasets": datasets,
        "open_export": open_modal and bool(datasets),
        "export_action": EXPORT_PATH,
        "export_from": (today - timedelta(days=DEFAULT_DAYS - 1)).isoformat(),
        "export_to": today.isoformat(),
        "export_max_days": MAX_RANGE_DAYS,
    }


async def _build_file(session: AsyncSession, request: ExportRequest) -> tuple[bytes, int]:
    columns = request.dataset.columns
    rows = [typed_row(columns, row) async for row in export_rows(session, request)]
    if request.file_format == "xlsx":
        return await asyncio.to_thread(xlsx_bytes, request.dataset.title, columns, rows), len(rows)
    return await asyncio.to_thread(csv_bytes, columns, rows), len(rows)


def register_finance_export_pages(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    @app.get(EXPORT_PATH)
    async def finance_export(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ) -> Response:
        params = request.query_params
        try:
            shop_id = export_scope(staff)
            export = parse_export_request(
                dataset=params.get("dataset", ""), start=params.get("from", ""), end=params.get("to", ""),
                file_format=params.get("format", "xlsx"), shop_id=shop_id,
            )
            if not can_shop(authz_from_staff(staff), export.dataset.perm):
                raise PermissionError("به این بخش مالی دسترسی ندارید")
        except PermissionError as exc:
            return RedirectResponse(f"{FINANCE_PAGE}?err={quote(str(exc))}", status_code=303)
        except ValueError as exc:
            return RedirectResponse(f"{FINANCE_PAGE}?export=1&err={quote(str(exc))}", status_code=303)
        content, count = await _build_file(session, export)
        add_staff_action(
            session, actor_from_staff(staff, shop_id=shop_id), action="finance_export", target_type="export",
            target_id=None, amount=count, reason=export.filename,
        )
        await session.commit()
        return Response(
            content=content, media_type=MEDIA_TYPES[export.file_format],
            headers={
                "Content-Disposition": f'attachment; filename="{export.filename}"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
