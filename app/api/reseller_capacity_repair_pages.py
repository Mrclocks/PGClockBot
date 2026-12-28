"""Owner-only action: re-read the existing limits of «ظرفیت فعلی» resellers that were saved as zero."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.platform_identity import is_explicit_owner_staff
from app.services.reseller_capacity_repair import repair_current_capacity_snapshots, repair_summary
from app.services.table_bulk import redirect_bulk

REPAIR_PATH = "/resellers/repair-capacity"
SETTINGS_URL = "/resellers/settings?section=plans"
DENIED = "فقط مالک اصلی می‌تواند ظرفیت‌ها را از پاسارگارد دوباره بخواند"


def register_reseller_capacity_repair_pages(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    @app.post(REPAIR_PATH)
    async def repair_capacity(
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        if not is_explicit_owner_staff(staff):
            return redirect_bulk("/resellers", err=DENIED)
        return redirect_bulk(SETTINGS_URL, ok=repair_summary(await repair_current_capacity_snapshots(session)))
