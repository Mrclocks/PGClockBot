"""Admin PasarGuard nodes — list + ops parity with web /pg/nodes."""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.pg_entries import PG_HUB_CALLBACK, PG_NODES_CALLBACK
from app.bot.pg_forms import open_callback
from app.bot.pg_object_forms import NODE_FORM
from app.bot.pg_screens import ROOT
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services.formatting import node_status_fa
from app.services.report_rich_screens import pg_nodes_rich
from app.services.redact import user_safe_error
from app.services.pg_access import staff_pg_action
from app.services import bot_feedback_texts as feedback
import logging

logger = logging.getLogger(__name__)


router = Router(name="admin_pg_nodes")


async def _pg_object_gate(
    db_user: BotUser,
    *,
    action: str,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
    callback=None,
    message=None,
    object_id: int | None = None,
    callback_data: str | None = None,
    notify: bool = True,
):
    """Principal + AuthzContext + object-scope gate (not ``_is_admin``)."""
    from app.services.bot_pg_object_authz import authorize_bot_pg_object_op

    data = callback_data
    if data is None and callback is not None:
        data = getattr(callback, "data", None)
    gate = await authorize_bot_pg_object_op(
        session,
        db_user=db_user,
        kind="nodes",
        action=action,  # type: ignore[arg-type]
        callback_data=data,
        object_id=object_id,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
    )
    if not gate.allowed and notify:
        if callback is not None:
            await callback.answer(gate.user_message, show_alert=True)
        elif message is not None:
            await message.answer(gate.user_message)
    return gate


def _err_msg(exc: Exception) -> str:
    return user_safe_error(exc, fallback="خطا در ارتباط با پاسارگارد")


def _nodes_list_kb(items: list, staff: dict | None = None) -> InlineKeyboardMarkup:
    tools = [
        InlineKeyboardButton(text=label, callback_data=data)
        for action, label, data in (
            ("create", "➕ ساخت نود", open_callback(NODE_FORM.key)),
            ("reconnect", "♻️ اتصال مجدد همه", "adm:pg:nreconall"),
        )
        if staff_pg_action(staff or {}, "nodes", action)
    ]
    rows: list[list[InlineKeyboardButton]] = [tools] if tools else []
    for n in items[:25]:
        if not isinstance(n, dict):
            continue
        nid = n.get("id")
        if nid is None:
            continue
        name = str(n.get("name") or n.get("address") or nid)[:28]
        status = node_status_fa(n.get("status") or n.get("connection_status"))
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{nid} {name} — {status}"[:60],
                    callback_data=f"adm:pg:n:{nid}",
                )
            ]
        )
    rows.append([kb.back_button(None, PG_HUB_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _node_detail_kb(nid: int, staff: dict | None = None) -> InlineKeyboardMarkup:
    """The actions this role may take on the node, two to a row; each tap is checked again."""
    entries = (
        ("update", "✏️ ویرایش", open_callback(NODE_FORM.key, nid)),
        ("stats", "📊 مصرف روزانه", f"{ROOT}:nu:{nid}"),
        ("reconnect", "♻️ اتصال مجدد", f"adm:pg:recon:{nid}"),
        ("reconnect", "🔄 همگام‌سازی", f"adm:pg:nsync:{nid}"),
        ("update", "🧹 ریست مصرف", f"adm:pg:nresetask:{nid}"),
        ("update", "⏯ روشن/خاموش", f"adm:pg:ntog:{nid}"),
        ("delete", "🗑 حذف", f"adm:pg:ndelask:{nid}"),
    )
    buttons = [
        InlineKeyboardButton(text=label, callback_data=data)
        for action, label, data in entries if staff_pg_action(staff or {}, "nodes", action)
    ]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [kb.back_button(None, PG_NODES_CALLBACK)]])


def _node_detail_text(n: dict) -> str:
    nid = n.get("id")
    name = html.escape(str(n.get("name") or "—"))
    addr = html.escape(str(n.get("address") or n.get("host") or "—"))
    port = n.get("port")
    status = node_status_fa(n.get("status") or n.get("connection_status"))
    conn = html.escape(str(n.get("connection_type") or "—"))
    lines = [
        f"🕸 <b>نود #{html.escape(str(nid))}</b>",
        "",
        f"نام: <b>{name}</b>",
        f"آدرس: <code>{addr}{(':' + str(port)) if port else ''}</code>",
        f"وضعیت: <b>{html.escape(status)}</b>",
        f"اتصال: <code>{conn}</code>",
    ]
    core = n.get("core_config_id")
    if core is not None:
        lines.append(f"هسته: <code>{html.escape(str(core))}</code>")
    return "\n".join(lines)


async def _render_nodes_list(callback: CallbackQuery, gate) -> None:
    from app.services.bot_pg_object_authz import list_scoped_pg_objects

    try:
        items = await list_scoped_pg_objects(gate, kind="nodes")
    except Exception as e:
        if callback.message:
            await safe_edit_text(
                callback.message,
                f"خطا: {_err_msg(e)}",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[kb.back_button(None, PG_HUB_CALLBACK)]]
                ),
            )
        return
    if not isinstance(items, list):
        items = []
    lines = ["🕸 <b>نودهای پاسارگارد</b>\n"]
    if not items:
        lines.append("نودی یافت نشد.")
    else:
        for n in items[:25]:
            if not isinstance(n, dict):
                continue
            nid = n.get("id")
            name = html.escape(str(n.get("name") or n.get("address") or nid))
            status = node_status_fa(n.get("status") or n.get("connection_status"))
            addr = html.escape(str(n.get("address") or n.get("host") or "—"))
            port = n.get("port")
            loc = f"{addr}{(':' + str(port)) if port else ''}"
            lines.append(f"#{nid} <b>{name}</b> — {html.escape(status)}\n<code>{loc}</code>")
    if callback.message:
        await safe_edit_text(
            callback.message,
            "\n\n".join(lines)[:3900],
            reply_markup=_nodes_list_kb(items, gate.staff),
            rich_message=pg_nodes_rich(items),
        )


@router.callback_query(F.data == "adm:pg:nodes")
async def pg_nodes(
    callback: CallbackQuery,
    db_user: BotUser,
    state: FSMContext | None = None,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="list",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    if state is not None:
        await state.set_state(None)
    await callback.answer()
    await _render_nodes_list(callback, gate)


@router.callback_query(F.data.regexp(r"^adm:pg:n:\d+$"))
async def pg_node_detail(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="read",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    n = gate.pg_object
    nid = int((n or {}).get("id") or 0)
    await callback.answer()
    if not isinstance(n, dict) or nid <= 0:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    if callback.message:
        await safe_edit_text(
            callback.message,
            _node_detail_text(n),
            reply_markup=_node_detail_kb(nid, gate.staff),
        )


@router.callback_query(F.data.startswith("adm:pg:recon:"))
async def pg_recon(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="reconnect",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed or gate.pg_client is None or gate.pg_object is None:
        return
    node_id = int(gate.pg_object.get("id") or 0)
    try:
        await gate.pg_client.reconnect_node(node_id)
        await callback.answer("درخواست اتصال مجدد ارسال شد ✅", show_alert=True)
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)


@router.callback_query(F.data == "adm:pg:nreconall")
async def pg_recon_all(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="reconnect",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed or gate.pg_client is None:
        return
    try:
        await gate.pg_client.reconnect_all_nodes()
        await callback.answer("اتصال مجدد همه نودها ارسال شد ✅", show_alert=True)
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)


@router.callback_query(F.data.startswith("adm:pg:nsync:"))
async def pg_node_sync(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="reconnect",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed or gate.pg_client is None or gate.pg_object is None:
        return
    node_id = int(gate.pg_object.get("id") or 0)
    try:
        await gate.pg_client.sync_node(node_id)
        await callback.answer("همگام‌سازی انجام شد ✅", show_alert=True)
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)


@router.callback_query(F.data.regexp(r"^adm:pg:nresetask:\d+$"))
async def pg_node_reset_ask(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="update",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    nid = int((gate.pg_object or {}).get("id") or 0)
    await callback.answer()
    if callback.message:
        await safe_edit_text(
            callback.message,
            f"🧹 مصرف نود <b>#{nid}</b> ریست شود؟",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="✅ بله، ریست",
                            callback_data=f"adm:pg:nreset:{nid}",
                        )
                    ],
                    [InlineKeyboardButton(text="⬅️ انصراف", callback_data=f"adm:pg:n:{nid}")],
                ]
            ),
        )


@router.callback_query(F.data.regexp(r"^adm:pg:nreset:\d+$"))
async def pg_node_reset(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="update",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed or gate.pg_client is None or gate.pg_object is None:
        return
    node_id = int(gate.pg_object.get("id") or 0)
    try:
        await gate.pg_client.reset_node(node_id)
        await callback.answer("مصرف نود ریست شد ✅", show_alert=True)
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)
        return
    if callback.message:
        try:
            n = await gate.pg_client.get_node(node_id)
            await safe_edit_text(
                callback.message,
                _node_detail_text(n) if isinstance(n, dict) else f"نود #{node_id}",
                reply_markup=_node_detail_kb(node_id, gate.staff),
            )
        except Exception:
            logger.debug("pg_node_reset: ignored failure", exc_info=True)


@router.callback_query(F.data.regexp(r"^adm:pg:ntog:\d+$"))
async def pg_node_toggle(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    from app.services.bot_pg_object_authz import sanitize_pg_object_write_payload

    gate = await _pg_object_gate(
        db_user,
        action="update",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed or gate.pg_client is None or gate.pg_object is None:
        return
    node_id = int(gate.pg_object.get("id") or 0)
    try:
        node = gate.pg_object
        st = str((node or {}).get("status") or "").lower()
        new_status = "connected" if st in {"disabled", "error", "limited"} else "disabled"
        await gate.pg_client.modify_node(
            node_id, sanitize_pg_object_write_payload({"status": new_status})
        )
        await callback.answer("وضعیت نود تغییر کرد ✅", show_alert=True)
        if callback.message:
            n = await gate.pg_client.get_node(node_id)
            await safe_edit_text(
                callback.message,
                _node_detail_text(n) if isinstance(n, dict) else f"نود #{node_id}",
                reply_markup=_node_detail_kb(node_id, gate.staff),
            )
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)


@router.callback_query(F.data.regexp(r"^adm:pg:ndelask:\d+$"))
async def pg_node_del_ask(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="delete",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed:
        return
    nid = int((gate.pg_object or {}).get("id") or 0)
    await callback.answer()
    if callback.message:
        await safe_edit_text(
            callback.message,
            f"🗑 نود <b>#{nid}</b> حذف شود؟\nاین عمل برگشت‌ناپذیر است.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="🗑 بله، حذف کن",
                            callback_data=f"adm:pg:ndel:{nid}",
                        )
                    ],
                    [InlineKeyboardButton(text="⬅️ انصراف", callback_data=f"adm:pg:n:{nid}")],
                ]
            ),
        )


@router.callback_query(F.data.regexp(r"^adm:pg:ndel:\d+$"))
async def pg_node_delete(
    callback: CallbackQuery,
    db_user: BotUser,
    session: AsyncSession | None = None,
    is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None,
    reseller_owner_id: int | None = None,
):
    gate = await _pg_object_gate(
        db_user,
        action="delete",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
    )
    if not gate.allowed or gate.pg_client is None or gate.pg_object is None:
        return
    node_id = int(gate.pg_object.get("id") or 0)
    try:
        await gate.pg_client.delete_node(node_id)
        await callback.answer("نود حذف شد ✅", show_alert=True)
    except Exception as e:
        await callback.answer(_err_msg(e), show_alert=True)
        return
    list_gate = await _pg_object_gate(
        db_user,
        action="list",
        session=session,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        callback=callback,
        notify=False,
    )
    if list_gate.allowed:
        await _render_nodes_list(callback, list_gate)
