"""The first-run wizard's «ریستور بکاپ» path: upload a backup, see its check, restore, then log in.

Every route sits under ``/setup/`` so the setup gate and the CSRF origin check in the panel's middleware run
first; once setup is complete the middleware sends these paths to ``/``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.api.backup_pages import store_backup_upload
from app.runtime import BOOT_ID
from app.services.backup import RESTORE_CONFIRM_PHRASE, resolve_stale_restore_status
from app.services.setup_restore import (
    WizardRestoreRefused,
    check_backup,
    finish_wizard_restore,
    restore_in_progress,
    start_wizard_restore,
)
from app.services.setup_wizard import begin_setup

logger = logging.getLogger(__name__)

RESTORE_PAGE = "/setup/restore"


def _back(*, err: str = "", check: str = "", ok: str = "") -> RedirectResponse:
    query = "&".join(
        f"{key}={quote(value)}" for key, value in (("check", check), ("err", err), ("ok", ok)) if value
    )
    return RedirectResponse(RESTORE_PAGE + (f"?{query}" if query else ""), status_code=303)


def register_setup_restore_pages(app: FastAPI, *, render: Callable) -> None:
    @app.get(RESTORE_PAGE, response_class=HTMLResponse)
    async def setup_restore_page(request: Request) -> Response:
        finished = await asyncio.to_thread(finish_wizard_restore)
        if finished is not None:
            return RedirectResponse(finished.target, status_code=303)
        begin_setup()
        status = await asyncio.to_thread(resolve_stale_restore_status)
        running = status.get("state") == "running" or bool(status.get("awaiting_restart"))
        check_id = (request.query_params.get("check") or "").strip()
        report = None
        if check_id and not running:
            report = await asyncio.to_thread(check_backup, check_id)
        return render(request, "setup_restore.html", {
            "restore_status": status,
            "running": running,
            "check_id": check_id if report is not None else "",
            "report": report.as_dict() if report is not None else None,
            "missing_backup": bool(check_id) and report is None and not running,
            "restore_confirm_phrase": RESTORE_CONFIRM_PHRASE,
            "flash_err": request.query_params.get("err"),
            "flash_ok": request.query_params.get("ok"),
        })

    @app.post(RESTORE_PAGE + "/upload")
    async def setup_restore_upload(file: UploadFile = File(...), passphrase: str = Form("")) -> Response:
        if await asyncio.to_thread(restore_in_progress):
            return _back(err="یک ریستور در حال اجراست؛ تا پایان آن صبر کنید.")
        result = await store_backup_upload(file, passphrases=(passphrase,))
        if not result.get("ok"):
            return _back(err=str(result.get("error")))
        return _back(check=str(result.get("id") or ""), ok="بکاپ آپلود شد؛ نتیجهٔ بررسی را ببینید.")

    @app.post(RESTORE_PAGE + "/start")
    async def setup_restore_start(
        backup_id: str = Form(...),
        restore_env: str = Form(""),
        confirm_phrase: str = Form(""),
    ) -> Response:
        # Release the pool before the database is replaced (the restore also stops new work at its gate).
        from app.db.session import engine  # deferred: the engine is built from DATABASE_URL at import time

        try:
            await engine.dispose()
            await asyncio.to_thread(
                start_wizard_restore, backup_id,
                restore_env=restore_env in {"1", "on", "true", "yes"}, confirm_phrase=confirm_phrase,
            )
        except WizardRestoreRefused as exc:
            return _back(err=str(exc), check=backup_id)
        return _back()

    @app.get(RESTORE_PAGE + "/status")
    async def setup_restore_status() -> JSONResponse:
        finished = await asyncio.to_thread(finish_wizard_restore)
        status = await asyncio.to_thread(resolve_stale_restore_status)
        body = {
            "state": status.get("state"), "percent": status.get("percent") or 0, "step": status.get("step") or "",
            "step_key": status.get("step_key") or "", "message": status.get("message") or "",
            "awaiting_restart": bool(status.get("awaiting_restart")), "restart_required": bool(status.get("restart_required")),
            "boot_id": BOOT_ID,
            "finish": None if finished is None else {"target": finished.target, "complete": finished.complete},
        }
        return JSONResponse(body, headers={"Cache-Control": "no-store"})
