"""«گزارش مصرف» of a usage-billed representative: its own page in «اشتراک من», and the owner's page in «مالی»."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.reseller_subscription_pages import shop_owner_context
from app.db.models import BotUser, ResellerProfile
from app.services.billing import is_payg
from app.services.finance_desks import visible_finance_tabs
from app.services.formatting import customer_name
from app.services.pasarguard import get_pg
from app.services.payg_usage_report import usage_report

MINE = "/my-subscription/usage"
OWNER = "/finance/payg"
_ID_MAX = 2**31 - 1


def register_payg_usage_pages(
    app: FastAPI, *, render: Callable, require_admin: Callable, require_staff: Callable, get_db: Callable
) -> None:
    @app.get(MINE, response_class=HTMLResponse)
    async def my_usage(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ) -> Any:
        _owner, profile = await shop_owner_context(session, staff)
        if not is_payg(profile):
            return RedirectResponse("/my-subscription", status_code=303)
        return render(request, "payg_usage.html", {
            "staff": staff, "report": await usage_report(session, profile, get_pg()), "shop_name": "",
            "back": "/my-subscription/charges", "back_label": "هزینه‌ها",
        })

    @app.get(f"{OWNER}/{{shop_id}}", response_class=HTMLResponse)
    async def shop_usage(
        shop_id: int, request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> Any:
        profile = None
        if 0 < shop_id <= _ID_MAX:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
        if profile is None or not is_payg(profile):
            return RedirectResponse(OWNER, status_code=303)
        person = await session.get(BotUser, shop_id)
        access = await visible_finance_tabs(session, staff)
        return render(request, "payg_usage.html", {
            "staff": staff, "report": await usage_report(session, profile, get_pg()), "finance_access": access,
            "shop_name": customer_name(person) if person is not None else "", "back": OWNER, "back_label": "نمایندگان مصرفی",
        })
