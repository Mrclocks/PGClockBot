"""Admin backup / restore routes for the web panel."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.services.backup import (
    clear_idle_restore_status,
    create_backup,
    delete_backup,
    get_backup_path,
    MAX_UPLOAD_BYTES,
    new_upload_temp_path,
    RESTORE_CONFIRM_PHRASE,
    resolve_stale_restore_status,
    save_uploaded_backup_file,
    start_restore_async,
)
from app.services.backup_export import PassphraseMissing, build_export, drop_export, saved_passphrase
from app.services.backup_settings import prune_to_configured_retention
from app.services.backup_telegram import BackupTelegramError, send_backup, send_test_message
from app.services.numbers import to_fa_digits
from app.services.redact import user_safe_error
from app.services.restore_preflight import preflight
from app.services.setup_wizard import detect_server_ip
from app.services.web_numbers import display_datetime

logger = logging.getLogger(__name__)


def _wants_json(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    xrw = (request.headers.get("x-requested-with") or "").lower()
    return "application/json" in accept or xrw in {"xmlhttprequest", "fetch"}


def _status_payload() -> dict:
    st = resolve_stale_restore_status()
    try:
        from app.runtime import BOOT_ID, PID
        from app.services.updates import local_version

        st = dict(st)
        st["boot_id"] = BOOT_ID
        st["pid"] = PID
        st["current_version"] = local_version()
    except Exception:
        logger.debug("_status_payload: ignored failure", exc_info=True)
    return st


async def _after_manual_backup(session: AsyncSession, result: dict) -> str:
    """Apply the retention limit and Telegram delivery to a backup the admin just made; returns a flash suffix."""
    await prune_to_configured_retention(session)
    try:
        sent = await send_backup(
            session, Path(str(result.get("path"))), include_env=bool(result.get("include_env")),
            caption=f"💾 بکاپ PGClockBot — {display_datetime(result.get('created_at'))}",
        )
    except Exception:  # noqa: BLE001 - a failed delivery must not hide a good backup
        logger.exception("manual backup telegram delivery failed")
        return " — ارسال به تلگرام ناموفق بود"
    return {"ok": " — برای تلگرام هم ارسال شد", "skipped": " — برای تلگرام ارسال نشد؛ دلیل در «وضعیت ارسال به تلگرام» آمده است",
            "error": " — ارسال به تلگرام ناموفق بود"}.get(sent, "")


UPLOAD_CHUNK_BYTES = 1024 * 1024
RESTORE_SECTION = "/settings?tab=backup&section=restore"


def _preflight_payload(path: Path) -> dict:
    """The restore check of ``path`` as the restore modal shows it (dates and sizes already formatted)."""
    payload = preflight(path, server_ip=detect_server_ip).as_dict()
    facts = payload.get("facts")
    if facts:
        facts["created_at_label"] = display_datetime(facts.get("created_at"))
        facts["size_label"] = to_fa_digits(facts.get("size_human") or "")
    return payload


async def _receive_upload(file: UploadFile, dest: Path) -> bool:
    """Stream the upload to ``dest`` in chunks; True when it is larger than allowed (and stops early)."""
    handle = await asyncio.to_thread(dest.open, "wb")
    received = 0
    try:
        while chunk := await file.read(UPLOAD_CHUNK_BYTES):
            received += len(chunk)
            if received > MAX_UPLOAD_BYTES:
                return True
            await asyncio.to_thread(handle.write, chunk)
    finally:
        await asyncio.to_thread(handle.close)
    return False


async def store_backup_upload(file: UploadFile, *, passphrases: Sequence[str] = ()) -> dict:
    """Receive an uploaded backup (plain or encrypted) and keep it when it validates; ``{"ok", "error" | "id", "filename"}``."""
    received = await asyncio.to_thread(new_upload_temp_path)
    try:
        too_large = await _receive_upload(file, received)
    except OSError:
        logger.warning("receiving a backup upload failed", exc_info=True)
        await asyncio.to_thread(received.unlink, missing_ok=True)
        return {"ok": False, "error": "ذخیرهٔ فایل آپلودشده روی سرور ممکن نشد؛ فضای دیسک را بررسی کنید."}
    if too_large:
        await asyncio.to_thread(received.unlink, missing_ok=True)
        return {"ok": False, "error": "حجم بکاپ بیش از ۵۰۰ مگابایت است"}
    result = await asyncio.to_thread(save_uploaded_backup_file, received, filename=file.filename or "", passphrases=passphrases)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "آپلود نامعتبر"}
    return result


def register_backup_pages(app, *, render, require_admin, get_db):
    @app.get("/settings/backup", response_class=HTMLResponse)
    async def backup_redirect(staff: dict = Depends(require_admin)):
        return RedirectResponse("/settings?tab=backup", status_code=303)

    @app.get("/backup/status")
    async def backup_status(staff: dict = Depends(require_admin)):
        """JSON progress for restore (and last known status) — polled by settings UI."""
        return JSONResponse(_status_payload())

    @app.post("/backup/clear")
    async def backup_clear(staff: dict = Depends(require_admin)):
        return JSONResponse({"ok": True, "status": clear_idle_restore_status()})

    @app.post("/backup/telegram-test")
    async def backup_telegram_test(
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            delivered = await send_test_message(session)
        except BackupTelegramError as exc:
            return RedirectResponse("/settings?tab=backup&err=" + quote(str(exc)), status_code=303)
        if not delivered:
            return RedirectResponse(
                "/settings?tab=backup&err=" + quote("پیام آزمایشی ارسال نشد؛ توکن و شناسهٔ چت را بررسی کنید و ربات را در آن چت شروع کنید."),
                status_code=303,
            )
        return RedirectResponse("/settings?tab=backup&ok=" + quote(f"پیام آزمایشی برای {delivered} گیرنده ارسال شد."), status_code=303)

    @app.post("/backup/create")
    async def backup_create(
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
        note: str = Form(""),
        include_env: str = Form(""),
        confirm_include_env: str = Form(""),
    ):
        want_env = str(include_env) in {"1", "on", "true", "yes"}
        confirmed = str(confirm_include_env) in {"1", "on", "true", "yes"}
        # Phase 2: .env is opt-in and requires an explicit second confirm field.
        if want_env and not confirmed:
            return RedirectResponse(
                "/settings?tab=backup&err="
                + quote(
                    "بکاپ با .env نیاز به تأیید امنیتی دوم دارد "
                    "(توکن‌ها و اسرار داخل فایل می‌روند)."
                ),
                status_code=303,
            )
        try:
            result = await asyncio.to_thread(
                create_backup,
                note=note,
                include_env=want_env and confirmed,
                created_by=f"web:{staff.get('username') or 'admin'}",
            )
        except Exception as e:
            logger.warning("Backup creation failed", exc_info=True)
            return RedirectResponse(
                "/settings?tab=backup&err="
                + quote(
                    f"ساخت بکاپ ناموفق بود: {user_safe_error(e)} "
                    "علت محتمل: فضای دیسک یا قفل فایل. "
                    "راه حل: فضای دیسک و دسترسی به data/backups را بررسی کنید و دوباره تلاش کنید."
                ),
                status_code=303,
            )
        env_note = (
            " — شامل .env (اسرار)"
            if result.get("include_env")
            else " — بدون .env"
        )
        sent_note = await _after_manual_backup(session, result)
        if result.get("limit_warning"):
            sent_note += f" — {result['limit_warning']}"
        return RedirectResponse(
            "/settings?tab=backup&ok="
            + quote(
                f"بکاپ ساخته شد: {result.get('filename')} "
                f"({result.get('size_human')}){env_note}{sent_note}"
            ),
            status_code=303,
        )

    @app.get("/backup/download/{backup_id}")
    async def backup_download(
        backup_id: str, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ):
        """The backup as it may leave the server: encrypted with the saved passphrase."""
        path = get_backup_path(backup_id)
        if not path:
            return RedirectResponse(
                "/settings?tab=backup&err=" + quote("بکاپ یافت نشد"),
                status_code=303,
            )
        try:
            sealed = await build_export(session, path)
        except PassphraseMissing as exc:
            return RedirectResponse("/settings?tab=backup&err=" + quote(str(exc)), status_code=303)
        except OSError:
            logger.warning("encrypting a backup for download failed", exc_info=True)
            return RedirectResponse(
                "/settings?tab=backup&err=" + quote("ساخت نسخهٔ رمزدار ممکن نشد؛ فضای دیسک را بررسی کنید."),
                status_code=303,
            )
        return FileResponse(
            sealed,
            filename=sealed.name,
            media_type="application/octet-stream",
            background=BackgroundTask(drop_export, sealed),
        )

    @app.post("/backup/delete/{backup_id}")
    async def backup_delete(backup_id: str, staff: dict = Depends(require_admin)):
        ok = delete_backup(backup_id)
        if not ok:
            return RedirectResponse(
                "/settings?tab=backup&err=" + quote("حذف بکاپ ممکن نشد"),
                status_code=303,
            )
        return RedirectResponse(
            "/settings?tab=backup&ok=" + quote("بکاپ حذف شد"),
            status_code=303,
        )

    @app.get("/backup/preflight/{backup_id}")
    async def backup_preflight(backup_id: str, staff: dict = Depends(require_admin)):
        """What restoring this saved backup will do here; nothing changes until the admin confirms."""
        path = get_backup_path(backup_id)
        if not path:
            return JSONResponse({"ok": False, "error": "بکاپ یافت نشد"}, status_code=404)
        try:
            payload = await asyncio.to_thread(_preflight_payload, path)
        except OSError:
            logger.warning("restore preflight failed for %s", path.name, exc_info=True)
            return JSONResponse({"ok": False, "error": "خواندن فایل بکاپ ممکن نشد؛ دوباره تلاش کنید."}, status_code=500)
        return JSONResponse({"ok": True, **payload})

    @app.post("/backup/restore/{backup_id}")
    async def backup_restore(
        request: Request,
        backup_id: str,
        staff: dict = Depends(require_admin),
        restore_env: str = Form(""),
        confirm_phrase: str = Form(""),
    ):
        confirm_ok = (confirm_phrase or "").strip() == RESTORE_CONFIRM_PHRASE
        wants_json = _wants_json(request)

        def err(msg: str, *, code: int = 400, status=None):
            if wants_json:
                body = {"ok": False, "error": msg}
                if status is not None:
                    body["status"] = status
                return JSONResponse(body, status_code=code)
            return RedirectResponse(
                RESTORE_SECTION + "&err=" + quote(msg),
                status_code=303,
            )

        if not confirm_ok:
            return err(f"برای شروع ریستور باید «{RESTORE_CONFIRM_PHRASE}» را بنویسید")
        path = get_backup_path(backup_id)
        if not path:
            return err("بکاپ یافت نشد", code=404)
        st = resolve_stale_restore_status()
        if st.get("state") == "running":
            return err("یک عملیات ریستور در حال اجراست", code=409, status=st)
        if st.get("awaiting_restart"):
            return err(
                "ریستور قبلی در انتظار راه‌اندازی مجدد است",
                code=409,
                status=st,
            )
        # Release DB connections before swapping the file
        from app.db.session import engine

        await engine.dispose()
        result = start_restore_async(
            path,
            restore_env=str(restore_env) in {"1", "on", "true", "yes"},
            safety_backup=True,
            restart=True,
            actor=f"web:{staff.get('username') or 'admin'}",
        )
        if not result.get("ok"):
            if wants_json:
                return JSONResponse(result, status_code=409)
            return err(result.get("error") or "شروع ریستور ممکن نشد", code=409)

        if wants_json:
            return JSONResponse(result)

        # Progressive enhancement: classic form POST — land on backup tab with ops UI.
        return RedirectResponse(RESTORE_SECTION, status_code=303)

    @app.post("/backup/upload")
    async def backup_upload(
        staff: dict = Depends(require_admin),
        file: UploadFile = File(...),
        then: str = Form(""),
        passphrase: str = Form(""),
        session: AsyncSession = Depends(get_db),
    ):
        back = RESTORE_SECTION if then == "restore" else "/settings?tab=backup"
        result = await store_backup_upload(file, passphrases=(passphrase, await saved_passphrase(session)))
        if not result.get("ok"):
            return RedirectResponse(back + "&err=" + quote(str(result.get("error"))), status_code=303)
        check = "&check=" + quote(str(result.get("id") or "")) if then == "restore" else ""
        return RedirectResponse(
            back + check + "&ok=" + quote(f"بکاپ آپلود شد: {result.get('filename')}"),
            status_code=303,
        )
