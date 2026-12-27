"""«مالی» › «گزارش» › «تغییر بستهٔ نمایندگان», for the platform owner only."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.finance_desks import visible_finance_tabs
from app.services.package_change_report import normalize_period, package_change_report

PAGE = "/finance/packages"


def register_package_change_pages(app: FastAPI, *, render: Callable, require_admin: Callable, get_db: Callable) -> None:
    @app.get(PAGE, response_class=HTMLResponse)
    async def package_changes(
        request: Request, period: str = "", staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> Any:
        report = await package_change_report(session, normalize_period(period))
        return render(request, "package_changes.html",
                      {"staff": staff, "report": report, "finance_access": await visible_finance_tabs(session, staff)})
