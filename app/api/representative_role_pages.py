"""Owner actions on the PasarGuard roles of representatives: make a risky one safe, add the ready-made one."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Path
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.pasarguard import get_pg
from app.services.pg_role_admin import RoleRefused
from app.services.pg_role_ceiling import RoleCeilingError
from app.services.representative_role import add_safe_role
from app.services.representative_warnings import make_role_safe

logger = logging.getLogger(__name__)

LIST_URL = "/resellers"
# The ready-made role is added on the settings page of the representatives.
SETTINGS_URL = "/resellers/settings"
ID_MAX = 2**31 - 1
FAILED = "پاسارگارد این تغییر را تأیید نکرد؛ فهرست را دوباره باز کنید و اگر هشدار ماند تکرار کنید"
ADD_FAILED = "ساخت نقش در پاسارگارد تأیید نشد؛ اتصال پاسارگارد را بررسی کنید و دوباره بزنید"
ADDED = "نقش امن «نماینده» در پاسارگارد آماده است؛ آن را در پلن نمایندگی یا هنگام ساخت نماینده انتخاب کنید"


async def _answer(work: Awaitable[str | None], *, back: str = LIST_URL, failed: str = FAILED) -> RedirectResponse:
    try:
        query = f"ok={quote(await work or ADDED, safe='')}"
    except (RoleRefused, RoleCeilingError) as exc:
        query = f"err={quote(str(exc), safe='')}"
    except Exception:
        logger.exception("representative role change failed")
        query = f"err={quote(failed, safe='')}"
    return RedirectResponse(f"{back}?{query}", status_code=303)


def register_representative_role_pages(app: FastAPI, *, require_admin: Callable, get_db: Callable) -> None:
    @app.post("/resellers/roles/safe")
    async def add_representative_role(_staff: dict = Depends(require_admin)) -> RedirectResponse:
        return await _answer(add_safe_role(get_pg()), back=SETTINGS_URL, failed=ADD_FAILED)

    @app.post("/resellers/roles/{role_id}/make-safe")
    async def make_representative_role_safe(
        role_id: int = Path(gt=0, le=ID_MAX), _staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        return await _answer(make_role_safe(session, get_pg(), role_id))
