"""«دلیل‌های رد رسید» page: a shop's receipt rejection reasons, built-in and its own.

The shop comes from the signed-in staff only: the platform owner edits the platform's reasons, a shop's staff
with ``shop_settings`` edit their own shop's, and anyone else is refused. Rules live in
``app.services.receipt_reject_reasons``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.db_safe import rollback_quiet
from app.services.numbers import normalize_digits
from app.services.customer_trust import score_explainer
from app.services.receipt_reject_reasons import (
    CUSTOMER_TEXT_MAX,
    MAX_CUSTOM_REASONS,
    PENALTY_MAX,
    PERMISSION,
    TITLE_MAX,
    ReasonDraft,
    RejectReasonError,
    create_reason,
    draft_of,
    duration_choices,
    get_reason,
    list_reasons,
    reasons_shop,
    remove_reason,
    set_enabled,
    update_reason,
)

PAGE = "/receipt-reasons"
NEW_KEY = "new"
# Fixed result messages; the address carries only the code, never text to show.
RESULTS = {
    "created": "دلیل اضافه شد.",
    "saved": "دلیل ذخیره شد.",
    "shown": "دلیل در فهرست رد رسید نشان داده می‌شود.",
    "hidden": "دلیل از فهرست رد رسید پنهان شد.",
    "deleted": "دلیل حذف شد.",
    "reset": "دلیل به متن پیش‌فرض برگشت.",
}


def _done(code: str) -> RedirectResponse:
    return RedirectResponse(f"{PAGE}?ok={code}", status_code=303)


def _number(raw: str) -> int | str:
    digits = normalize_digits(raw).strip()
    return int(digits) if digits.isascii() and digits.isdigit() and len(digits) <= 4 else raw


async def _saved_draft(
    session: AsyncSession, shop_id: int | None, ref: str, typed: ReasonDraft, penalty: str, duration: str
) -> ReasonDraft:
    """The submitted fields over the stored reason, so what the form does not send stays as it was."""
    base = ReasonDraft("", "") if ref == NEW_KEY else draft_of(
        await get_reason(session, shop_id, ref, include_disabled=True)
    )
    return replace(
        typed, title=typed.title or base.title, penalty=_number(penalty) if penalty else base.penalty,
        # «0» is the form's «for good».
        duration_days=(_number(duration) or None) if duration else base.duration_days,
    )


async def _run_action(session: AsyncSession, shop_id: int | None, ref: str, action: str) -> str:
    """Run one row action; returns its result code."""
    if action == "remove":
        return "deleted" if await remove_reason(session, shop_id, ref) else "reset"
    if action not in {"show", "hide"}:
        raise RejectReasonError("درخواست نامعتبر است")
    await set_enabled(session, shop_id, ref, action == "show")
    return "shown" if action == "show" else "hidden"


def register_receipt_reason_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    require_shop = require_perm(PERMISSION)

    def shop_of(staff: dict = Depends(require_shop)) -> int | None:
        try:
            return reasons_shop(staff)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None

    async def page(
        request: Request, session: AsyncSession, staff: dict, shop_id: int | None, *,
        error: str | None = None, reopen: tuple[str, ReasonDraft] | None = None,
    ) -> HTMLResponse:
        reasons = await list_reasons(session, shop_id, include_disabled=True)
        own = sum(not reason.is_system for reason in reasons)
        context = {
            "staff": staff, "score_explainer": score_explainer(), "reasons": reasons, "can_add": own < MAX_CUSTOM_REASONS, "max_custom": MAX_CUSTOM_REASONS,
            "duration_choices": duration_choices, "penalty_max": PENALTY_MAX, "title_max": TITLE_MAX, "customer_text_max": CUSTOMER_TEXT_MAX,
            "reopen_key": reopen[0] if reopen else None, "reopen_draft": reopen[1] if reopen else None,
            "flash_ok": None if error else RESULTS.get(request.query_params.get("ok") or ""), "flash_err": error,
        }
        return render(request, "receipt_reasons.html", context, status_code=400 if error else 200)

    @app.get(PAGE, response_class=HTMLResponse)
    async def reasons_page(
        request: Request, staff: dict = Depends(require_shop), shop_id: int | None = Depends(shop_of),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        return await page(request, session, staff, shop_id)

    @app.post(PAGE + "/{ref}")
    async def reason_save(
        ref: str, request: Request, title: str = Form(""), customer_text: str = Form(""), is_enabled: str = Form(""),
        penalty: str = Form(""), duration: str = Form(""),
        staff: dict = Depends(require_shop), shop_id: int | None = Depends(shop_of),
        session: AsyncSession = Depends(get_db),
    ):
        typed = ReasonDraft(title, customer_text, _number(penalty), _number(duration) or None, is_enabled == "1")
        try:
            draft = await _saved_draft(session, shop_id, ref, typed, penalty, duration)
            if ref == NEW_KEY:
                await create_reason(session, shop_id, draft)
            else:
                await update_reason(session, shop_id, ref, draft)
            await session.commit()
        except RejectReasonError as exc:
            await rollback_quiet(session)
            return await page(request, session, staff, shop_id, error=str(exc), reopen=(ref, typed))
        return _done("created" if ref == NEW_KEY else "saved")

    @app.post(PAGE + "/{ref}/{action}")
    async def reason_action(
        ref: str, action: str, request: Request,
        staff: dict = Depends(require_shop), shop_id: int | None = Depends(shop_of),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            code = await _run_action(session, shop_id, ref, action)
            await session.commit()
        except RejectReasonError as exc:
            await rollback_quiet(session)
            return await page(request, session, staff, shop_id, error=str(exc))
        return _done(code)
