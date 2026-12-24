"""Internal panel ticketing pages: reseller / pg_staff ↔ platform admin."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Ticket
from app.services.formatting import customer_name
from app.services.person_tags import tags_of
from app.services.ticket_scope import staff_ticket_in_scope, ticket_shop_clause
from app.services.panel_sidebar_counts import refresh_work_counts
from app.services.panel_tickets import (
    PRIORITY_BADGE,
    PRIORITY_LABELS,
    STATUS_BADGE,
    STATUS_LABELS,
    actor_from_staff,
    can_access_panel_tickets,
    create_ticket,
    get_ticket,
    list_tickets,
    mark_viewed,
    reply_ticket,
    resolve_ticket_attachment_path,
    save_ticket_attachment,
    set_status,
    sidebar_unread_count,
    unread_from_tickets,
)
from app.services.redact import user_safe_error
from app.services.db_safe import rollback_quiet
from app.services.ticket_web_answers import UPLOAD_MAX, WebAnswer, answer_from_web
from app.services.ticket_attachments import AttachmentUnavailable, attachment_media, download_ticket_attachment
from app.services.ticket_categories import list_categories
from app.services.ticket_canned import VARIABLES_HELP as CANNED_VARIABLES_HELP, fill_canned, list_canned
from app.services.ticket_rules import (
    GROUP_TITLE as TICKET_RULES_GROUP,
    SUBJECT_HINT,
    SUBJECT_MAX,
    SUBJECT_TOO_LONG,
    TAB_KEY as TICKET_RULES_TAB,
)
from app.services.shop_scope import is_platform_admin, runs_a_shop, shop_owner_id
from app.services.outage_reports import count_open_incidents
from app.services.support_nav import can_open_outage_reports, support_tabs
import logging

logger = logging.getLogger(__name__)

NOT_DELIVERED = "پاسخ ثبت شد اما به تلگرام کاربر نرسید (شاید ربات را بسته باشد)."

TICKET_RULES_NEXT = "/tickets?supports=1&stab=rules"

_OK_FLASH = {
    "created": "تیکت ثبت شد",
    "replied": "پاسخ ثبت شد",
    "status": "وضعیت تیکت به‌روز شد",
    "tg_replied": "پاسخ به کاربر در تلگرام ارسال شد",
    "tg_closed": "تیکت کاربر بسته شد",
    "tg_noted": "یادداشت داخلی ثبت شد",
}


async def _open_incidents(session: AsyncSession, staff: dict) -> int:
    """How many outages customers report right now, for the row that leads there; 0 for staff who may not open it."""
    shop_id = None if is_platform_admin(staff) else shop_owner_id(staff)
    if not can_open_outage_reports(staff) or not (is_platform_admin(staff) or shop_id):
        return 0
    return await count_open_incidents(session, shop_id)


def _staff_can_manage_bot_tickets(staff: dict) -> bool:
    if is_platform_admin(staff):
        return True
    return runs_a_shop(staff) and "tickets" in (staff.get("permissions") or [])


async def _bot_ticket_in_scope(session: AsyncSession, staff: dict, ticket: Ticket) -> bool:
    """Tenant isolation for Telegram Ticket rows."""
    return staff_ticket_in_scope(staff, ticket)


def _bot_user_label(user: BotUser | None, user_id: int) -> str:
    from app.services.formatting import bot_user_ticket_who

    return bot_user_ticket_who(user, fallback_id=user_id)


def _bot_user_telegram_id(user: BotUser | None) -> int | None:
    from app.services.formatting import bot_user_telegram_id

    return bot_user_telegram_id(user)


async def _staff_sender_tg(session: AsyncSession, staff: dict) -> int:
    uid = staff.get("bot_user_id")
    if not uid:
        return 0
    try:
        row = await session.get(BotUser, int(uid))
    except Exception:
        return 0
    if row and row.telegram_id:
        return int(row.telegram_id)
    return 0


async def _answer_bot_ticket(session: AsyncSession, ticket: Ticket, web: WebAnswer, staff: dict) -> bool:
    """Save and send the answer with the main bot (a shop ticket goes out through its shop's bot)."""
    from app.bot import create_bot  # the bot package imports this app; loaded only when an answer is sent

    bot = create_bot()
    try:
        return await answer_from_web(bot, session, ticket, web, sender_tg=await _staff_sender_tg(session, staff),
                                     actor_name=staff.get("username") or staff.get("role"))
    finally:
        await bot.session.close()


def _ticket_rules_form(setting_groups: dict) -> dict:
    """The «قوانین تیکت» section of the support settings modal."""
    return {
        "ticket_rules_tab_groups": [TICKET_RULES_GROUP],
        "ticket_rules_groups": {TICKET_RULES_GROUP: setting_groups[TICKET_RULES_GROUP]},
    }


def register_panel_tickets_pages(app: FastAPI, *, render, require_staff, get_db) -> None:
    @app.get("/tickets", response_class=HTMLResponse)
    async def tickets_page(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        view: int | None = None,
        tg: int | None = None,
        new: int | None = None,
    ):
        if not can_access_panel_tickets(staff):
            return RedirectResponse("/home", status_code=303)

        from app.services import tickets as bot_tickets

        panel_tickets = await list_tickets(session, staff, limit=150)
        tg_tickets: list[Ticket] = []
        tg_users: dict[int, BotUser] = {}
        show_tg = _staff_can_manage_bot_tickets(staff)
        chosen_category = request.query_params.get("cat", "")
        # A category id only narrows the desk's own list; another desk's id simply matches nothing.
        category_clause = Ticket.category_id == int(chosen_category) if chosen_category.isdigit() else true()
        if show_tg:
            if is_platform_admin(staff):
                tg_tickets = list(
                    (
                        await session.execute(
                            select(Ticket)
                            .where(ticket_shop_clause(None), category_clause)
                            .order_by(Ticket.id.desc())
                            .limit(100)
                        )
                    )
                    .scalars()
                    .all()
                )
            else:
                rid = shop_owner_id(staff)
                if rid:
                    tg_tickets = list(
                        (
                            await session.execute(
                                select(Ticket)
                                .where(ticket_shop_clause(rid), category_clause)
                                .order_by(Ticket.id.desc())
                                .limit(100)
                            )
                        )
                        .scalars()
                        .all()
                    )
            uids = {int(t.user_id) for t in tg_tickets if t.user_id}
            if uids:
                rows = (
                    await session.execute(select(BotUser).where(BotUser.id.in_(uids)))
                ).scalars().all()
                tg_users = {int(u.id): u for u in rows}

        active_ticket = None
        if view is not None:
            active_ticket = await get_ticket(session, staff, int(view))
            if active_ticket is not None:
                changed = await mark_viewed(session, staff, active_ticket)
                if changed:
                    for row in panel_tickets:
                        if row.id == active_ticket.id:
                            row.answered_unread = active_ticket.answered_unread
                            row.owner_unread = active_ticket.owner_unread
                            break

        canned_replies: list = []
        canned_prefill = ""
        ticket_categories: list = []
        if show_tg:
            desk = None if is_platform_admin(staff) else shop_owner_id(staff)
            canned_replies = await list_canned(session, desk)
            ticket_categories = await list_categories(session, desk)

        active_tg_ticket = None
        active_tg_user = None
        if tg is not None and show_tg:
            active_tg_ticket = await bot_tickets.get_ticket(session, int(tg))
            if active_tg_ticket is not None:
                if not await _bot_ticket_in_scope(session, staff, active_tg_ticket):
                    active_tg_ticket = None
                else:
                    active_tg_user = await session.get(BotUser, int(active_tg_ticket.user_id))
                    chosen = request.query_params.get("canned", "")
                    reply = next((r for r in canned_replies if chosen.isdigit() and r.id == int(chosen)), None)
                    if reply is not None:
                        canned_prefill = await fill_canned(session, reply, active_tg_ticket)

        tickets_unread = unread_from_tickets(panel_tickets, staff)
        request.state.panel_tickets_unread = tickets_unread
        await refresh_work_counts(session, request, staff)

        ok_key = (request.query_params.get("ok") or "").strip()
        flash_ok = _OK_FLASH.get(ok_key, ok_key or None)
        if request.query_params.get("saved") == "1" and not flash_ok:
            flash_ok = "ذخیره شد."

        open_supports = request.query_params.get("supports") in {"1", "true", "yes"}

        can_manage_supports = staff.get("role") == "admin" or (
            runs_a_shop(staff) and "shop_settings" in (staff.get("permissions") or [])
        )

        tg_rows = [
            {
                "ticket": t,
                "user_id": int(t.user_id),
                "user_name": customer_name(tg_users.get(int(t.user_id)), fallback_id=int(t.user_id)),
                "telegram_id": _bot_user_telegram_id(tg_users.get(int(t.user_id))),
            }
            for t in tg_tickets
        ]

        ctx = {
            "staff": staff,
            "panel_tickets": panel_tickets,
            "tg_tickets": tg_tickets,
            "tg_rows": tg_rows,
            "person_tags": await tags_of(session, staff, [*tg_users.values(), active_tg_user]),
            "show_tg": show_tg,
            "active_ticket": active_ticket,
            "active_tg_ticket": active_tg_ticket,
            "active_tg_user": active_tg_user,
            "active_tg_user_label": _bot_user_label(
                active_tg_user, int(active_tg_ticket.user_id) if active_tg_ticket else 0
            ),
            "active_tg_telegram_id": _bot_user_telegram_id(active_tg_user),
            "open_new": bool(new),
            "status_labels": STATUS_LABELS,
            "priority_labels": PRIORITY_LABELS,
            "subject_max": SUBJECT_MAX,
            "subject_hint": SUBJECT_HINT,
            "subject_too_long": SUBJECT_TOO_LONG,
            "status_badge": STATUS_BADGE,
            "priority_badge": PRIORITY_BADGE,
            "is_owner": is_platform_admin(staff),
            "can_create": actor_from_staff(staff)["is_opener"],
            "support_tabs": support_tabs(staff),
            "open_incidents": await _open_incidents(session, staff),
            "flash_ok": flash_ok,
            "flash_err": request.query_params.get("err"),
            "tickets_unread": tickets_unread,
            "can_manage_supports": can_manage_supports,
            "open_supports_modal": open_supports and can_manage_supports,
            "support_contacts": [],
            "support_contacts_json": "[]",
            "values": {},
            "support_text_tab_groups": [],
            "support_text_groups": {},
            "supports_save_action": "/supports/save",
            "supports_delete_action": "/supports/delete",
            "support_text_action": (
                "/settings?tab=supports&next="
                + quote("/tickets?supports=1&stab=text")
            ),
            "canned_replies": canned_replies,
            "ticket_categories": ticket_categories,
            "category_titles": {int(c.id): c.title for c in ticket_categories},
            "category_filter": request.query_params.get("cat", ""),
            "canned_prefill": canned_prefill,
            "canned_variables": CANNED_VARIABLES_HELP,
            "ticket_rules_tab_groups": [],
            "ticket_rules_groups": {},
            "ticket_rules_action": f"/settings?tab={TICKET_RULES_TAB}&next=" + quote(TICKET_RULES_NEXT),
        }

        if can_manage_supports:
            from app.services.button_styles import item_button_style_options
            from app.services.support_contacts import dump_support_contacts, get_support_contacts
            from app.services.users import SETTING_GROUPS, TAB_SETTING_GROUPS, get_all_settings

            ctx["item_style_options"] = item_button_style_options(
                inherit_label="ارث از پشتیبانی"
            )

            # Owner settings only for real Owner. Missing shop scope → empty, never Owner fallback.
            if is_platform_admin(staff):
                ctx["support_contacts"] = await get_support_contacts(session, reseller_id=None)
                ctx["support_contacts_json"] = dump_support_contacts(ctx["support_contacts"])
                values = await get_all_settings(session)
                ctx["values"] = values
                names = TAB_SETTING_GROUPS.get("supports") or []
                ctx["support_text_tab_groups"] = names
                ctx["support_text_groups"] = {
                    n: SETTING_GROUPS[n] for n in names if n in SETTING_GROUPS
                }
                ctx.update(_ticket_rules_form(SETTING_GROUPS))
            else:
                rid = shop_owner_id(staff)
                if rid:
                    ctx["support_contacts"] = await get_support_contacts(
                        session, reseller_id=rid
                    )
                    ctx["support_contacts_json"] = dump_support_contacts(ctx["support_contacts"])
                    values = await get_all_settings(session, reseller_id=rid)
                    ctx["values"] = values
                    names = TAB_SETTING_GROUPS.get("supports") or []
                    ctx["support_text_tab_groups"] = names
                    ctx["support_text_groups"] = {
                        n: SETTING_GROUPS[n] for n in names if n in SETTING_GROUPS
                    }
                    ctx["supports_save_action"] = "/shop-supports/save"
                    ctx["supports_delete_action"] = "/shop-supports/delete"
                    ctx["support_text_action"] = (
                        "/shop-settings?tab=supports&next="
                        + quote("/tickets?supports=1&stab=text")
                    )
                    ctx.update(_ticket_rules_form(SETTING_GROUPS))
                    ctx["ticket_rules_action"] = (
                        f"/shop-settings?tab={TICKET_RULES_TAB}&next=" + quote(TICKET_RULES_NEXT)
                    )
                # else: leave empty defaults — fail-closed

        return render(request, "tickets.html", ctx)

    @app.post("/tickets/panel/create")
    async def tickets_panel_create(
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        subject: str = Form(...),
        body: str = Form(""),
        priority: str = Form("normal"),
        attachment: UploadFile | None = File(None),
    ):
        if not can_access_panel_tickets(staff) or not actor_from_staff(staff)["is_opener"]:
            return RedirectResponse(
                "/tickets?err=" + quote("فقط نماینده / ادمین فرعی می‌تواند تیکت بسازد"),
                status_code=303,
            )
        try:
            att = await save_ticket_attachment(attachment)
            ticket = await create_ticket(
                session,
                staff,
                subject=subject,
                body=body,
                priority=priority,
                attachment=att,
            )
            return RedirectResponse(f"/tickets?ok=created&view={ticket.id}", status_code=303)
        except Exception as exc:
            logger.warning("Ticket action failed", exc_info=True)
            return RedirectResponse(
                f"/tickets?err={quote(user_safe_error(exc))}&new=1",
                status_code=303,
            )

    @app.get("/tickets/panel/{ticket_id}/attachment/{message_id}")
    async def tickets_panel_attachment(
        ticket_id: int,
        message_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        if not can_access_panel_tickets(staff):
            raise HTTPException(403, "forbidden")
        ticket = await get_ticket(session, staff, ticket_id)
        if not ticket:
            raise HTTPException(404, "not found")
        msg = next((m for m in (ticket.messages or []) if int(m.id) == int(message_id)), None)
        if not msg or not msg.attachment_path:
            raise HTTPException(404, "not found")
        path = resolve_ticket_attachment_path(msg.attachment_path)
        if not path:
            raise HTTPException(404, "not found")
        return FileResponse(
            path,
            filename=msg.attachment_name or path.name,
            media_type=msg.attachment_mime or "application/octet-stream",
            content_disposition_type="attachment",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/tickets/panel/{ticket_id}/reply")
    async def tickets_panel_reply(
        ticket_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        body: str = Form(""),
        attachment: UploadFile | None = File(None),
    ):
        if not can_access_panel_tickets(staff):
            return RedirectResponse("/tickets?err=" + quote("دسترسی ندارید"), status_code=303)
        # Authorize ticket access before writing any bytes to disk
        existing = await get_ticket(session, staff, ticket_id)
        if not existing:
            return RedirectResponse("/tickets?err=" + quote("تیکت یافت نشد"), status_code=303)
        att = None
        try:
            att = await save_ticket_attachment(attachment, ticket_id=ticket_id)
            await reply_ticket(session, staff, ticket_id, body=body, attachment=att)
            return RedirectResponse(f"/tickets?ok=replied&view={ticket_id}", status_code=303)
        except Exception as exc:
            logger.warning("Ticket action failed", exc_info=True)
            if att and att[0]:
                path = resolve_ticket_attachment_path(att[0])
                if path:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
            return RedirectResponse(
                f"/tickets?err={quote(user_safe_error(exc))}&view={ticket_id}",
                status_code=303,
            )

    @app.post("/tickets/panel/{ticket_id}/status")
    async def tickets_panel_status(
        ticket_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        status: str = Form(...),
    ):
        if not can_access_panel_tickets(staff):
            return RedirectResponse("/tickets?err=" + quote("دسترسی ندارید"), status_code=303)
        try:
            await set_status(session, staff, ticket_id, status=status)
            return RedirectResponse(f"/tickets?ok=status&view={ticket_id}", status_code=303)
        except Exception as exc:
            logger.warning("Ticket action failed", exc_info=True)
            return RedirectResponse(
                f"/tickets?err={quote(user_safe_error(exc))}&view={ticket_id}",
                status_code=303,
            )

    @app.post("/tickets/bot/{ticket_id}/reply")
    async def tickets_bot_reply(
        ticket_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        body: str = Form(""),
        attachment: UploadFile | None = File(None),
    ):
        from app.services import tickets as bot_tickets

        if not _staff_can_manage_bot_tickets(staff):
            return RedirectResponse("/tickets?err=" + quote("دسترسی ندارید"), status_code=303)
        ticket = await bot_tickets.get_ticket(session, int(ticket_id))
        if not ticket or not await _bot_ticket_in_scope(session, staff, ticket):
            return RedirectResponse("/tickets?err=" + quote("تیکت یافت نشد"), status_code=303)
        # One byte past the limit is enough to refuse a file that is too large.
        file_data = await attachment.read(UPLOAD_MAX + 1) if attachment is not None and attachment.filename else None
        web = WebAnswer(body, file_data, attachment.filename if attachment is not None else None)
        try:
            delivered = await _answer_bot_ticket(session, ticket, web, staff)
        except ValueError as exc:
            await rollback_quiet(session)
            return RedirectResponse(f"/tickets?err={quote(user_safe_error(exc))}&tg={ticket_id}", status_code=303)
        if not delivered:
            return RedirectResponse(f"/tickets?err={quote(NOT_DELIVERED)}&tg={ticket_id}", status_code=303)
        return RedirectResponse(f"/tickets?ok=tg_replied&tg={ticket_id}", status_code=303)

    @app.get("/tickets/bot/{ticket_id}/attachment/{message_id}")
    async def tickets_bot_attachment(
        ticket_id: int,
        message_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        """A customer's photo or file, fetched from Telegram by the desk's own bot; always a download."""
        from app.services import tickets as bot_tickets

        if not _staff_can_manage_bot_tickets(staff):
            raise HTTPException(403, "forbidden")
        ticket = await bot_tickets.get_ticket(session, int(ticket_id))
        if not ticket or not await _bot_ticket_in_scope(session, staff, ticket):
            raise HTTPException(404, "not found")
        msg = next((m for m in ticket.messages or [] if int(m.id) == int(message_id) and m.attachment_file_id), None)
        if msg is None:
            raise HTTPException(404, "not found")
        try:
            content = await download_ticket_attachment(session, ticket.reseller_id, msg.attachment_file_id)
        except AttachmentUnavailable:
            raise HTTPException(404, "فایل در دسترس نیست") from None
        media_type, extension = attachment_media(msg.attachment_kind, msg.attachment_name)
        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="ticket-{int(ticket.id)}-{int(msg.id)}.{extension}"',
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/tickets/bot/{ticket_id}/note")
    async def tickets_bot_note(
        ticket_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        body: str = Form(""),
    ):
        from app.services import tickets as bot_tickets

        if not _staff_can_manage_bot_tickets(staff):
            return RedirectResponse("/tickets?err=" + quote("دسترسی ندارید"), status_code=303)
        ticket = await bot_tickets.get_ticket(session, int(ticket_id))
        if not ticket or not await _bot_ticket_in_scope(session, staff, ticket):
            return RedirectResponse("/tickets?err=" + quote("تیکت یافت نشد"), status_code=303)
        try:
            await bot_tickets.add_internal_note(session, ticket, body, await _staff_sender_tg(session, staff))
        except ValueError as exc:
            return RedirectResponse(f"/tickets?err={quote(str(exc))}&tg={ticket_id}", status_code=303)
        return RedirectResponse(f"/tickets?ok=tg_noted&tg={ticket_id}", status_code=303)

    @app.post("/tickets/bot/{ticket_id}/close")
    async def tickets_bot_close(
        ticket_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services import tickets as bot_tickets

        if not _staff_can_manage_bot_tickets(staff):
            return RedirectResponse("/tickets?err=" + quote("دسترسی ندارید"), status_code=303)
        ticket = await bot_tickets.get_ticket(session, int(ticket_id))
        if not ticket or not await _bot_ticket_in_scope(session, staff, ticket):
            return RedirectResponse("/tickets?err=" + quote("تیکت یافت نشد"), status_code=303)
        try:
            await bot_tickets.close_ticket(session, ticket)
            return RedirectResponse(
                f"/tickets?ok=tg_closed&tg={ticket_id}", status_code=303
            )
        except Exception as exc:
            logger.warning("Ticket action failed", exc_info=True)
            return RedirectResponse(
                f"/tickets?err={quote(user_safe_error(exc))}&tg={ticket_id}",
                status_code=303,
            )


async def panel_ticket_dashboard_alert(
    session: AsyncSession,
    staff: dict,
    *,
    unread: int | None = None,
) -> dict | None:
    """Banner data for dashboards — links to list only (no auto-open modal).

    Pass ``unread`` from ``request.state.panel_tickets_unread`` to avoid a second COUNT.
    """
    if unread is None:
        n = await sidebar_unread_count(session, staff)
    else:
        n = int(unread or 0)
    if n <= 0:
        return None

    if is_platform_admin(staff):
        return {
            "title": f"{n} تیکت خوانده‌نشده" if n > 1 else "یک تیکت خوانده‌نشده",
            "detail": "نماینده یا ادمین فرعی پیام جدیدی فرستاده است.",
            "href": "/tickets",
        }

    if n == 1:
        title = "پاسخ جدید برای تیکت پشتیبانی"
        detail = "ادمین اصلی به تیکت شما پاسخ داده است."
    else:
        title = f"{n} تیکت پاسخ‌داده‌شده دارید"
        detail = "پاسخ‌های جدید در صفحه پشتیبانی منتظر مشاهده‌اند."
    return {"title": title, "detail": detail, "href": "/tickets"}
