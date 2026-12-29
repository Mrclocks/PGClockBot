"""The first-run wizard's «مهاجرت از ربات دیگر» path: take the old bot's export, check it, import it.

Every route sits under ``/setup/``, so the setup gate and the CSRF origin check of the panel's middleware run
first. The one exception is ``RECEIVE_PATH``: the old bot's server posts there without a browser, and proves
itself with the one-time code of the command this page showed (see ``bot_migration.transfer``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from app.config import get_settings
from app.services.backup import MAX_UPLOAD_BYTES
from app.services.bot_migration import runner
from app.services.bot_migration.bundle import BundleError
from app.services.bot_migration.progress import EMPTY, REPORT_FILE, RUNNING, panel_connected
from app.services.bot_migration.source_data import telegram_id
from app.services.bot_migration.transfer import TransferCode, TransferRefused, ensure_code, open_sealed, sender_known
from app.services.setup_wizard import begin_setup, extend_setup_gate, is_local_setup_client, wizard_panel_url_hint
from app.services.update_channel import github_raw_url

logger = logging.getLogger(__name__)

MIGRATE_PAGE = "/setup/migrate"
RECEIVE_PATH = MIGRATE_PAGE + "/receive"
SENDER_HEADER, SEAL_HEADER = "x-transfer-id", "x-transfer-seal"
UPLOAD_CHUNK_BYTES = 1024 * 1024
TOO_LARGE = "حجم فایل بیش از ۵۰۰ مگابایت است."
NO_SPACE = "ذخیرهٔ فایل روی سرور ممکن نشد؛ فضای دیسک را بررسی کنید."
_HOST = re.compile(r"[A-Za-z0-9.\-]+(?::\d{1,5})?|\[[0-9A-Fa-f:]+\](?::\d{1,5})?")


class _TooLarge(ValueError):
    pass


def is_migration_sender(request: Request) -> bool:
    """A server that holds the live one-time code; such a request needs neither the gate cookie nor an Origin."""
    return (
        request.method == "POST" and request.url.path == RECEIVE_PATH
        and sender_known(request.headers.get(SENDER_HEADER) or "")
    )


def _back(*, err: str = "", ok: str = "") -> RedirectResponse:
    query = "&".join(f"{key}={quote(value)}" for key, value in (("err", err), ("ok", ok)) if value)
    return RedirectResponse(MIGRATE_PAGE + (f"?{query}" if query else ""), status_code=303)


async def _store(chunks: AsyncIterator[bytes], dest: Path) -> None:
    received = 0
    handle = await asyncio.to_thread(dest.open, "wb")
    try:
        async for chunk in chunks:
            received += len(chunk)
            if received > MAX_UPLOAD_BYTES:
                raise _TooLarge(TOO_LARGE)
            await asyncio.to_thread(handle.write, chunk)
    finally:
        await asyncio.to_thread(handle.close)


async def _file_chunks(file: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await file.read(UPLOAD_CHUNK_BYTES):
        yield chunk


async def _take(
    chunks: AsyncIterator[bytes], seal: str | None = None, *, accept: Callable[[Path], Awaitable[None]] = runner.accept_file,
) -> str:
    """Receive a file (sealed when ``seal`` is given) and hand it to the migration; an error text or ""."""
    received = opened = await asyncio.to_thread(runner.new_receive_path)
    try:
        await _store(chunks, received)
        if seal is not None:
            opened = received.with_suffix(".open")
            await asyncio.to_thread(open_sealed, received, opened, seal)
        await accept(opened)
    except (_TooLarge, BundleError, TransferRefused, runner.MigrationBusy) as exc:
        return str(exc)
    except OSError:
        logger.warning("receiving a migration file failed", exc_info=True)
        return NO_SPACE
    finally:
        for path in {received, opened}:
            await asyncio.to_thread(path.unlink, missing_ok=True)
    return ""


def _panel_address(request: Request, *, secure: bool) -> str:
    """How the old server reaches this panel: the address the operator's browser uses, unless that is local."""
    host = request.headers.get("host") or ""
    if _HOST.fullmatch(host) and host.partition(":")[0] != "localhost" and not is_local_setup_client(host.partition(":")[0]):
        return f"{'https' if secure else 'http'}://{host}"
    return wizard_panel_url_hint(str(get_settings().web_port)).rstrip("/")


def _command(request: Request, code: TransferCode, *, secure: bool) -> str:
    script = github_raw_url("scripts/migration_export.sh")
    return f"bash <(curl -fsSL {script}) --to {_panel_address(request, secure=secure)} --code {code.code}"


def _keep_gate_open(request: Request, response: Response, *, secure: bool) -> None:
    """The operator may work on the other server for a while; keep this wizard session alive meanwhile."""
    seconds, token = extend_setup_gate(), request.cookies.get("setup_gate")
    if token and seconds > 0:
        response.set_cookie(
            "setup_gate", token, httponly=True, samesite="strict", secure=secure, max_age=seconds, path="/",
        )


def _page_context(request: Request, state: dict[str, Any], secure: bool) -> dict[str, Any]:
    is_empty = state["phase"] == EMPTY
    return {
        "state": state, "running": state["phase"] in RUNNING, "panel_connected": panel_connected(),
        "command": _command(request, ensure_code(), secure=secure) if is_empty else "",
        "has_report": REPORT_FILE.is_file(),
        "flash_err": request.query_params.get("err") or state.get("error"), "flash_ok": request.query_params.get("ok"),
    }


def _register_file_routes(app: FastAPI) -> None:
    @app.post(MIGRATE_PAGE + "/upload")
    async def setup_migrate_upload(file: UploadFile = File(...)) -> Response:
        error = await _take(_file_chunks(file))
        return _back(err=error) if error else _back(ok="فایل خوانده شد.")

    @app.post(MIGRATE_PAGE + "/shop-file")
    async def setup_migrate_shop_file(file: UploadFile = File(...), representative: str = Form("")) -> Response:
        chosen = telegram_id(representative)
        if chosen is None:
            return _back(err="نماینده را انتخاب کنید.")
        error = await _take(_file_chunks(file), accept=lambda path: runner.accept_shop_file(path, chosen))
        return _back(err=error) if error else _back(ok="موجودی مشتری‌های این نماینده اضافه شد.")

    @app.post(RECEIVE_PATH)
    async def setup_migrate_receive(request: Request) -> Response:
        if not is_migration_sender(request):
            return JSONResponse({"ok": False}, status_code=403)
        error = await _take(request.stream(), seal=request.headers.get(SEAL_HEADER) or "")
        return JSONResponse({"ok": not error, "error": error}, status_code=422 if error else 200)


def register_setup_migration_pages(app: FastAPI, *, render: Callable, cookie_secure: Callable[[Request], bool]) -> None:
    _register_file_routes(app)

    @app.get(MIGRATE_PAGE, response_class=HTMLResponse)
    async def setup_migrate_page(request: Request) -> Response:
        begin_setup()
        state = await runner.current_state()
        secure = cookie_secure(request)
        context = await asyncio.to_thread(_page_context, request, state, secure)
        response = render(request, "setup_migration.html", context)
        response.headers["Cache-Control"] = "no-store"
        _keep_gate_open(request, response, secure=secure)
        return response

    @app.post(MIGRATE_PAGE + "/check")
    async def setup_migrate_check(
        panels: list[str] = Form(default=[]), groups: list[str] = Form(default=[]), gb_price: str = Form(""),
        approve_representatives: str = Form(""),
    ) -> Response:
        try:
            await runner.start_check(runner.parse_choices(panels, groups, gb_price, approve_representatives))
        except ValueError as exc:
            return _back(err=str(exc))
        return _back()

    @app.post(MIGRATE_PAGE + "/start")
    async def setup_migrate_start(confirm: str = Form(""), confirm_stopped: str = Form("")) -> Response:
        if confirm != "1":
            return _back(err="برای شروع، تأیید کنید که نتیجهٔ بررسی را دیده‌اید.")
        try:
            await runner.start_import(is_confirmed_stopped=confirm_stopped == "1")
        except runner.MigrationBusy as exc:
            return _back(err=str(exc))
        return _back()

    @app.post(MIGRATE_PAGE + "/reset")
    async def setup_migrate_reset() -> Response:
        try:
            await runner.start_over()
        except runner.MigrationBusy as exc:
            return _back(err=str(exc))
        return _back()

    @app.get(MIGRATE_PAGE + "/status")
    async def setup_migrate_status(request: Request) -> Response:
        state = await runner.current_state()
        body = json.dumps({"phase": state["phase"], "step": state.get("step") or ""})
        response = Response(body, media_type="application/json", headers={"Cache-Control": "no-store"})
        _keep_gate_open(request, response, secure=cookie_secure(request))
        return response

    @app.get(MIGRATE_PAGE + "/report")
    async def setup_migrate_report() -> Response:
        if not await asyncio.to_thread(REPORT_FILE.is_file):
            return _back(err="گزارشی ساخته نشده است.")
        return FileResponse(
            REPORT_FILE, media_type="text/csv; charset=utf-8", filename="pgclock-migration-report.csv",
            headers={"Cache-Control": "no-store"},
        )
