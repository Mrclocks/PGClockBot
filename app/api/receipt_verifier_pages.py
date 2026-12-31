"""«سرویس بررسی رسید» page: which external service reviews each shop's card receipts.

Only the platform owner opens it, for the main shop and every representative: the server calls the address, and
the service receives receipt photos and card numbers. Rules live in ``app.services.receipt_verifier_config``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.db_safe import rollback_quiet
from app.services.receipt_verifier import check_connection
from app.services.receipt_verifier_config import (
    OUTCOME_LABELS,
    TOKEN_MAX,
    TOKEN_MIN,
    Outcome,
    VerifierConfigError,
    VerifierDraft,
    add_verifier,
    list_verifiers,
    open_shops,
    remove_verifier,
    server_shop_labels,
    shop_of_key,
    toggle_verifier,
    update_verifier,
)
from app.services.url_safety import MAX_URL_LENGTH

PAGE = "/receipt-verifier"
NEW_KEY = "new"
# Fixed result messages; the address carries only the code, never text to show.
RESULTS = {
    "created": "سرویس ثبت شد. اول «تست اتصال» را بزنید.",
    "saved": "سرویس ذخیره شد.",
    "on": "روشن شد. رسید سفارش‌های تازه به سرویس می‌رود.",
    "off": "خاموش شد. رسیدها مثل قبل بررسی می‌شوند.",
    "removed": "سرویس حذف شد.",
    "tested": "اتصال برقرار است و سرویس درست جواب داد.",
}


@dataclass(frozen=True, slots=True)
class Reopened:
    """The window shown again after a refused save, with what was typed in it (never the token)."""

    key: str
    shop: str
    url: str
    is_enabled: bool


def _done(code: str) -> RedirectResponse:
    return RedirectResponse(f"{PAGE}?ok={code}", status_code=303)


def _failed_test(code: str | None) -> str | None:
    failures = {outcome.value: label for outcome, label in OUTCOME_LABELS.items() if outcome is not Outcome.OK}
    label = failures.get(code or "")
    return f"تست اتصال ناموفق بود: سرویس {label}." if label else None


async def _run_action(session: AsyncSession, shop_id: int | None, action: str) -> str:
    """Run one row action; returns its result code."""
    if action == "remove":
        await remove_verifier(session, shop_id)
        return "removed"
    if action not in {"on", "off"}:
        raise VerifierConfigError("درخواست نامعتبر است")
    await toggle_verifier(session, shop_id, is_enabled=action == "on")
    return action


def register_receipt_verifier_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_admin: Callable[..., object],
    get_db: Callable[..., object],
) -> None:
    async def page(
        request: Request, session: AsyncSession, staff: dict, *, error: str | None = None, reopen: Reopened | None = None,
    ) -> HTMLResponse:
        context = {
            "staff": staff, "verifiers": await list_verifiers(session), "shops": await open_shops(session),
            "server_shops": await server_shop_labels(session), "reopen": reopen,
            "token_min": TOKEN_MIN, "token_max": TOKEN_MAX, "url_max": MAX_URL_LENGTH,
            "flash_ok": None if error else RESULTS.get(request.query_params.get("ok") or ""),
            "flash_err": error or _failed_test(request.query_params.get("test")),
        }
        return render(request, "receipt_verifier.html", context, status_code=400 if error else 200)

    @app.get(PAGE, response_class=HTMLResponse)
    async def verifiers_page(
        request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        return await page(request, session, staff)

    @app.post(PAGE + "/{key}")
    async def verifier_save(
        key: str, request: Request, shop: str = Form(""), url: str = Form(""), token: str = Form(""),
        is_enabled: str = Form(""), staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ):
        draft = VerifierDraft(url, token.strip(), is_enabled == "1")
        try:
            if key == NEW_KEY:
                await add_verifier(session, shop_of_key(shop), draft)
            else:
                await update_verifier(session, shop_of_key(key), draft)
            await session.commit()
        except VerifierConfigError as exc:
            await rollback_quiet(session)
            typed = Reopened(key, shop, url[:MAX_URL_LENGTH], draft.is_enabled)
            return await page(request, session, staff, error=str(exc), reopen=typed)
        return _done("created" if key == NEW_KEY else "saved")

    @app.post(PAGE + "/{key}/test")
    async def verifier_test(
        key: str, request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ):
        try:
            outcome = await check_connection(session, shop_of_key(key))
        except VerifierConfigError as exc:
            return await page(request, session, staff, error=str(exc))
        return _done("tested") if outcome is Outcome.OK else RedirectResponse(f"{PAGE}?test={outcome.value}", status_code=303)

    @app.post(PAGE + "/{key}/{action}")
    async def verifier_action(
        key: str, action: str, request: Request,
        staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ):
        try:
            code = await _run_action(session, shop_of_key(key), action)
            await session.commit()
        except VerifierConfigError as exc:
            await rollback_quiet(session)
            return await page(request, session, staff, error=str(exc))
        return _done(code)
