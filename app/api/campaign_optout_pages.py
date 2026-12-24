"""Saves the shop's «قطع پیام‌های پیشنهادی» button choice from the campaigns page."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer_features import feature_scope, redirect
from app.services.campaign_optout_button import save_optout_button
from app.services.db_safe import rollback_quiet

CAMPAIGNS_PATH = "/campaigns"
OPTOUT_SECTION = "optout-button"
PERMISSION = "campaigns"


def register_campaign_optout_pages(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    @app.post(f"{CAMPAIGNS_PATH}/{OPTOUT_SECTION}")
    async def campaign_optout_button_save(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        # The shop comes from the signed-in staff member, never from the form.
        scope = feature_scope(staff, PERMISSION)
        form = await request.form()
        try:
            await save_optout_button(
                session,
                scope,
                enabled=str(form.get("optout_enabled", "")) == "1",
                label=str(form.get("optout_label", "")),
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return redirect(CAMPAIGNS_PATH, str(exc))
        return redirect(f"{CAMPAIGNS_PATH}?saved=1#{OPTOUT_SECTION}")
