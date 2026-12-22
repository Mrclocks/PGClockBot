"""Admin backup / restore via Telegram bot."""

from __future__ import annotations

import asyncio
import html
import tempfile
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy.ext.asyncio import AsyncSession
from aiogram.types import (
    CallbackQuery,
    Document,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.bot import keyboards as kb
from app.bot.auth import is_platform_admin as _is_admin
from app.bot.auth import require_bot_owner_handler
from app.bot.admin_menu_entries import BACKUP
from app.bot.nav_inline import admin_backup_hub_keyboard, with_inline_back
from app.bot.settings_groups import back_from_door
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services.chat_records import keep_sent
from app.services.redact import user_safe_error
from app.services.backup import (
    create_backup,
    delete_backup,
    get_backup_path,
    list_backups,
    restore_backup,
    save_uploaded_backup,
)
from app.services.backup_export import PassphraseMissing, exported, saved_passphrase
from app.services.backup_settings import prune_to_configured_retention
from app.services.updates import local_version
from app.services import bot_feedback_texts as feedback
from app.services.screen_titles import screen_caption, screen_heading
from app.services.users import get_all_settings


# Bot API getFile refuses larger files.
BOT_DOWNLOAD_LIMIT_BYTES = 20 * 1024 * 1024
UPLOAD_PROMPT = (
    "فایل بکاپ (.zip یا نسخهٔ رمزدار .zip.enc) را در همین گفتگو بفرستید (تا ۲۰ مگابایت).\n"
    "بزرگ‌تر از آن: وب‌پنل ← تنظیمات ← بکاپ ← ریستور (تا ۵۰۰ مگابایت)، یا منوی سرور (pgclock.sh) بدون سقف."
)

router = Router(name="admin_backup")


class BackupStates(StatesGroup):
    waiting_upload = State()
    waiting_passphrase = State()
    confirm_restore = State()


def _kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def backup_hub_markup(backups: list[dict] | None, ui: dict | None) -> InlineKeyboardMarkup:
    """The backup panel: create / upload actions, the backup files, «بازگشت» to the settings hub."""
    hub = admin_backup_hub_keyboard(ui)
    actions = [list(row) for row in hub.inline_keyboard[:-1]]  # its own «بازگشت» comes after the files
    files = with_inline_back(kb.backup_files_keyboard(backups), ui, back_from_door(BACKUP.callback))
    return InlineKeyboardMarkup(inline_keyboard=actions + [list(row) for row in files.inline_keyboard])


def _item_keyboard(backup_id: str) -> InlineKeyboardMarkup:
    """One backup file's actions; «بازگشت» returns to the backup panel."""
    return _kb(
        [
            [InlineKeyboardButton(text="⬇️ دریافت فایل", callback_data=f"adm:backup:dl:{backup_id}")],
            [
                InlineKeyboardButton(
                    text="♻️ ریستور (+.env)",
                    callback_data=f"adm:backup:restore:{backup_id}:1",
                )
            ],
            [
                InlineKeyboardButton(
                    text="♻️ ریستور (بدون .env)",
                    callback_data=f"adm:backup:restore:{backup_id}:0",
                )
            ],
            [InlineKeyboardButton(text="🗑 حذف", callback_data=f"adm:backup:del:{backup_id}")],
            [kb.back_button(None, "nv:adm:backup")],
        ]
    )


def _hub_text(backups: list[dict], ui: dict[str, str] | None = None) -> str:
    lines = [
        screen_heading(ui, "a.backup"),
        f"نسخه: <code>{local_version()}</code>",
        "",
    ]
    caption = screen_caption(ui, "a.backup")
    if caption:
        lines.extend([caption, ""])
    if not backups:
        lines.append("هنوز بکاپی ساخته نشده است.")
    else:
        lines.append(f"تعداد: <b>{len(backups)}</b> (نمایش ۸ مورد اخیر)")
        for b in backups[:8]:
            env = " · <b>شامل .env</b>" if b.get("include_env") else " · بدون .env"
            lines.append(
                f"• <code>{b['id']}</code> — {b.get('size_human')} — v{b.get('app_version')}{env}"
            )
    return "\n".join(lines)


@router.callback_query(F.data == "adm:backup")
@require_bot_owner_handler
async def backup_hub(callback: CallbackQuery, db_user: BotUser, state: FSMContext, session: AsyncSession):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await state.clear()
    await callback.answer()
    backups = await asyncio.to_thread(list_backups)
    if callback.message:
        await safe_edit_text(
            callback.message,
            _hub_text(backups, ui := await get_all_settings(session)),
            reply_markup=backup_hub_markup(backups, ui),
        )


def _env_confirm_keyboard() -> InlineKeyboardMarkup:
    return _kb(
        [
            [
                InlineKeyboardButton(
                    text="⚠️ بله — بکاپ با .env",
                    callback_data="adm:backup:create:env:yes",
                )
            ],
            [
                InlineKeyboardButton(
                    text="انصراف",
                    callback_data="adm:backup",
                )
            ],
        ]
    )


@router.callback_query(F.data == "adm:backup:create:env")
@require_bot_owner_handler
async def backup_create_env_ask(callback: CallbackQuery, db_user: BotUser):
    """Phase 2: with-.env path requires an explicit second confirm."""
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await callback.answer()
    text = (
        "⚠️ <b>تأیید بکاپ با .env</b>\n\n"
        "فایل <code>.env</code> شامل توکن ربات، رمزها و اسرار سرور است.\n"
        "اگر این بکاپ به چت/دیسک ناامن برود، اسرار لو می‌روند.\n\n"
        "ادامه می‌دهید؟"
    )
    if callback.message:
        await safe_edit_text(
            callback.message, text, reply_markup=_env_confirm_keyboard()
        )


@router.callback_query(F.data.startswith("adm:backup:create"))
@require_bot_owner_handler
async def backup_create(callback: CallbackQuery, db_user: BotUser, session: AsyncSession):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    data = callback.data or ""
    # Phase 2 defaults: plain create / :noenv → without .env.
    # With-.env only after explicit :env:yes (confirm step).
    if data == "adm:backup:create:env":
        # Handled by backup_create_env_ask (more specific filter); belt-and-suspenders.
        return await backup_create_env_ask(callback, db_user)
    if data.endswith(":env") and not data.endswith(":env:yes"):
        return await backup_create_env_ask(callback, db_user)
    include_env = data.endswith(":env:yes")
    await callback.answer("در حال ساخت…")
    try:
        result = await asyncio.to_thread(
            create_backup,
            note="telegram admin",
            include_env=include_env,
            created_by=f"tg:{db_user.telegram_id}",
        )
    except Exception as e:
        if callback.message:
            await callback.message.answer(f"❌ ساخت بکاپ انجام نشد:\n{user_safe_error(e)}")
        return
    await prune_to_configured_retention(session)
    path = Path(result["path"])
    caption = (
        f"✅ بکاپ آماده\n"
        f"<code>{result['filename']}</code>\n"
        f"حجم: {result['size_human']}\n"
        f"نسخه: <code>{result.get('app_version')}</code>\n"
        f".env: <b>{'شامل .env (اسرار)' if result.get('include_env') else 'بدون .env'}</b>"
    )
    if result.get("limit_warning"):
        caption += f"\n⚠️ {result['limit_warning']}"
    if callback.message:
        try:
            await _send_encrypted(callback.message, session, path, caption)
        except PassphraseMissing as exc:
            await callback.message.answer(f"{caption}\n\n🔐 {exc}")
        except Exception:
            await callback.message.answer(
                caption + f"\n\nفایل در تلگرام ارسال نشد (سقف ارسال ربات ۴۹ مگابایت است)."
                f"\nدانلود از وب‌پنل: تنظیمات ← بکاپ\nمسیر: <code>{path}</code>"
            )
        backups = await asyncio.to_thread(list_backups)
        await callback.message.answer(
            _hub_text(backups, ui := await get_all_settings(session)),
            reply_markup=backup_hub_markup(backups, ui),
        )


@router.callback_query(F.data.startswith("adm:backup:item:"))
@require_bot_owner_handler
async def backup_item(callback: CallbackQuery, db_user: BotUser):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    backup_id = callback.data.split(":", 3)[-1]
    path = get_backup_path(backup_id)
    if not path:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    backups = {b["id"]: b for b in await asyncio.to_thread(list_backups)}
    b = backups.get(backup_id) or {"id": backup_id, "filename": path.name}
    text = (
        f"📦 <b>بکاپ</b>\n"
        f"<code>{b.get('filename') or path.name}</code>\n"
        f"شناسه: <code>{backup_id}</code>\n"
        f"حجم: {b.get('size_human', '—')}\n"
        f"نسخه: <code>{b.get('app_version', '—')}</code>\n"
        f".env: <b>{'شامل .env (توکن‌ها و اسرار)' if b.get('include_env') else 'بدون .env'}</b>\n"
        f"{b.get('note') or ''}"
    )
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=_item_keyboard(backup_id))


async def _send_encrypted(message: Message, session: AsyncSession, path: Path, caption: str) -> None:
    async with exported(session, path) as sealed:
        with keep_sent():  # a backup file must stay downloadable
            await message.answer_document(FSInputFile(sealed, filename=sealed.name), caption=caption)


@router.callback_query(F.data.startswith("adm:backup:dl:"))
@require_bot_owner_handler
async def backup_download(callback: CallbackQuery, db_user: BotUser, session: AsyncSession):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    backup_id = callback.data.split(":", 3)[-1]
    path = get_backup_path(backup_id)
    if not path:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer("ارسال فایل…")
    if callback.message:
        try:
            await _send_encrypted(callback.message, session, path, f"⬇️ {path.name}")
        except PassphraseMissing as exc:
            await callback.message.answer(f"🔐 {exc}")
        except Exception as e:
            await callback.message.answer(
                f"❌ ارسال ممکن نشد (حجم زیاد؟):\n{user_safe_error(e)}"
            )


@router.callback_query(F.data.startswith("adm:backup:del:"))
@require_bot_owner_handler
async def backup_delete(callback: CallbackQuery, db_user: BotUser, session: AsyncSession):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    backup_id = callback.data.split(":", 3)[-1]
    ok = await asyncio.to_thread(delete_backup, backup_id)
    await callback.answer(feedback.DELETED if ok else "ناموفق", show_alert=not ok)
    backups = await asyncio.to_thread(list_backups)
    if callback.message:
        await safe_edit_text(
            callback.message,
            _hub_text(backups, ui := await get_all_settings(session)),
            reply_markup=backup_hub_markup(backups, ui),
        )


@router.callback_query(F.data.startswith("adm:backup:restore:"))
@require_bot_owner_handler
async def backup_restore_ask(callback: CallbackQuery, db_user: BotUser, state: FSMContext):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    # adm:backup:restore:{id}:{0|1}
    parts = callback.data.split(":")
    backup_id = parts[3]
    restore_env = parts[4] == "1" if len(parts) > 4 else True
    path = get_backup_path(backup_id)
    if not path:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await state.update_data(backup_id=backup_id, restore_env=restore_env)
    from app.bot.nav_input import ask_text

    prompt = (
        "⚠️ ریستور همه داده‌های فعلی را جایگزین می‌کند.\n"
        f"بکاپ: <code>{backup_id}</code>\n"
        f".env: {'بله' if restore_env else 'خیر'}\n\n"
        "برای تأیید همین پیام را بفرستید:\n<code>RESTORE</code>\n"
        "برای انصراف: انصراف"
    )
    await ask_text(
        callback,
        state,
        prompt=prompt,
        cancel_code="adm_bak",
        return_to=f"adm:backup:item:{backup_id}",
        fsm_state=BackupStates.confirm_restore,
        edit=False,
    )


@router.message(BackupStates.confirm_restore)
@require_bot_owner_handler
async def backup_restore_confirm(message: Message, session, db_user: BotUser, state: FSMContext):
    if not _is_admin(db_user):
        await state.clear()
        return
    text = (message.text or "").strip()
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(message, state, session, db_user):
            return
        await state.clear()
        await message.answer(feedback.CANCELLED)
        return
    if text != "RESTORE":
        await message.answer(
            "برای تأیید دقیقاً <code>RESTORE</code> را بفرستید یا انصراف.",
        )
        return
    data = await state.get_data()
    await state.clear()
    backup_id = data.get("backup_id")
    restore_env = bool(data.get("restore_env"))
    path = get_backup_path(str(backup_id or ""))
    if not path:
        await message.answer("بکاپ یافت نشد.")
        return
    await message.answer("⏳ در حال ریستور… سرویس ممکن است ری‌استارت شود.")
    from app.db.session import engine

    await engine.dispose()
    result = await asyncio.to_thread(
        restore_backup,
        path,
        restore_env=restore_env,
        safety_backup=True,
        restart=True,
        actor=f"tg:{db_user.telegram_id}",
    )
    if not result.get("ok"):
        # The reason can quote a path from inside an uploaded archive.
        await message.answer(f"❌ ریستور انجام نشد:\n{html.escape(str(result.get('error') or ''))}")
        return
    msg = "✅ ریستور انجام شد."
    for warning in result.get("warnings") or []:
        msg += f"\n⚠️ {html.escape(str(warning))}"
    if result.get("safety_id"):
        msg += f"\nبکاپ ایمنی: <code>{result['safety_id']}</code>"
    if result.get("restart_scheduled"):
        msg += "\nسرویس در حال راه‌اندازی مجدد است."
    await message.answer(msg)


@router.callback_query(F.data == "adm:backup:upload")
@require_bot_owner_handler
async def backup_upload_ask(callback: CallbackQuery, db_user: BotUser, state: FSMContext):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await callback.answer()
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=UPLOAD_PROMPT,
        cancel_code="adm_bak",
        return_to="adm:backup",
        fsm_state=BackupStates.waiting_upload,
        edit=True,
    )


async def _download_upload_bytes(bot: Bot, doc: Document) -> bytes:
    """Download an uploaded backup via a temp file that is always removed.

    File I/O runs in a thread so a large archive does not stall the event loop.
    """
    tmp_path = Path(await asyncio.to_thread(_new_temp_zip_path))
    try:
        await bot.download(doc, destination=tmp_path)
        return await asyncio.to_thread(tmp_path.read_bytes)
    finally:
        await asyncio.to_thread(tmp_path.unlink, missing_ok=True)


def _new_temp_zip_path() -> str:
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as buf:
        return buf.name


@router.message(BackupStates.waiting_upload, F.document)
@require_bot_owner_handler
async def backup_upload_file(message: Message, db_user: BotUser, state: FSMContext, session: AsyncSession):
    if not _is_admin(db_user):
        await state.clear()
        return
    doc = message.document
    if not doc:
        return
    name = (doc.file_name or "").lower()
    if not name.endswith((".zip", ".zip.enc")):
        await message.answer("فقط فایل .zip یا .zip.enc بکاپ پذیرفته می‌شود.")
        return
    if (doc.file_size or 0) > BOT_DOWNLOAD_LIMIT_BYTES:
        await message.answer(
            "ربات تلگرام فایل بزرگ‌تر از ۲۰ مگابایت را دریافت نمی‌کند. "
            "این بکاپ را از وب‌پنل ← بکاپ / ریستور ← ریستور ← «آپلود بکاپ» بارگذاری کنید (تا ۵۰۰ مگابایت)؛ "
            "بزرگ‌تر از آن را از منوی سرور (pgclock.sh ← Backup & restore) ریستور کنید."
        )
        return
    await _keep_upload(message, state, doc, passphrases=(await saved_passphrase(session),))


async def _keep_upload(message: Message, state: FSMContext, doc: Document, *, passphrases: tuple[str, ...]) -> None:
    """Download and check the file; an encrypted one that no passphrase opens asks for its passphrase."""
    await message.answer("⏳ در حال دریافت و بررسی…")
    try:
        content = await _download_upload_bytes(message.bot, doc)
        result = await asyncio.to_thread(
            save_uploaded_backup,
            content,
            filename=doc.file_name or "",
            passphrases=passphrases,
        )
    except Exception as e:
        await state.clear()
        await message.answer(f"❌ آپلود انجام نشد:\n{user_safe_error(e)}")
        return
    if result.get("needs_passphrase"):
        from app.bot.nav_input import ask_text  # app.bot.nav_input imports the handlers

        await state.update_data(upload_file_id=doc.file_id, upload_name=doc.file_name or "")
        await ask_text(
            message, state,
            prompt=f"🔐 {result['error']}\nرمز را بفرستید؛ پیام شما بلافاصله از گفتگو پاک می‌شود.",
            cancel_code="adm_bak", return_to="adm:backup", fsm_state=BackupStates.waiting_passphrase,
        )
        return
    await state.clear()
    if not result.get("ok"):
        await message.answer(f"❌ {html.escape(str(result.get('error') or ''))}")
        return
    await message.answer(
        f"✅ آپلود شد: <code>{result.get('filename')}</code>\n"
        f"شناسه: <code>{result.get('id')}</code>",
        reply_markup=_item_keyboard(result["id"]),
    )


@router.message(BackupStates.waiting_passphrase, F.text)
@require_bot_owner_handler
async def backup_upload_passphrase(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext):
    if not _is_admin(db_user):
        await state.clear()
        return
    text = (message.text or "").strip()
    if kb.is_cancel_text(text):
        await backup_upload_cancel(message, session, db_user, state)
        return
    from app.bot.nav_input import delete_user_message  # app.bot.nav_input imports the handlers

    await delete_user_message(message)
    data = await state.get_data()
    doc = Document(file_id=str(data.get("upload_file_id") or ""), file_unique_id="upload", file_name=data.get("upload_name"))
    await _keep_upload(message, state, doc, passphrases=(text,))


@router.message(BackupStates.waiting_upload)
async def backup_upload_cancel(message: Message, session, db_user: BotUser, state: FSMContext):
    text = (message.text or "").strip()
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(message, state, session, db_user):
            return
        await state.clear()
        await message.answer(feedback.CANCELLED)
        return
    await message.answer("یک فایل ZIP بفرستید یا انصراف.")
