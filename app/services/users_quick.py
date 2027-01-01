"""Quick ops on /users: staff DM, quick renew, scoped bulk message."""

from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from typing import Iterable

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Plan, UserService
from app.services.chat_records import keeps_sent
from app.services.group_message_text import checked_message_html
from app.services.message_buttons import (
    ButtonInput,
    ButtonRules,
    build_keyboard,
    make_buttons,
    sender_screen_labels,
    shop_may_link,
)
from app.services.message_html import html_visible_text
from app.services.numbers import to_fa_digits
from app.services.personal_texts import personal_bodies
from app.services.rich_text import utf16_len
from app.services.service_scope import list_customer_services
from app.services.staff_dm_photo import CAPTION_TEXT_MAX, TEXT_TOO_LONG, send_photo_message
from app.services.ticket_answer_message import AnswerUpload
from app.services.users_ops import (
    approx_expire_at,
    load_services_by_user_ids,
)

logger = logging.getLogger(__name__)

MAX_STAFF_MESSAGE_LEN = 2000
MAX_BULK_RECIPIENTS = 40
# Filled variables may lengthen the text; the header still fits Telegram's limit beside it.
FILLED_MESSAGE_LEN = 3900
_BULK_SEND_DELAY = 0.05

@dataclass(frozen=True, slots=True)
class StaffMessageText:
    """A checked staff message: as sent, and as the customer reads it (kept as the ticket's text)."""

    body_html: str
    plain: str


def staff_message_text(raw: str, *, allow_links: bool, with_photo: bool = False) -> StaffMessageText:
    """Staff text with the tags Telegram supports; ``ValueError`` when empty, too long or with broken tags.

    With a photo it is the photo's caption: shorter, and it may not be left empty either.
    """
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    body = checked_message_html(text, allow_links=allow_links)
    plain = html_visible_text(body).strip()
    if not plain:
        raise ValueError("متن پیام خالی است")
    if len(plain) > MAX_STAFF_MESSAGE_LEN:
        raise ValueError(f"متن پیام حداکثر {to_fa_digits(MAX_STAFF_MESSAGE_LEN)} کاراکتر باشد")
    # Telegram counts an emoji as two, and refuses the photo when its caption is over the limit.
    if with_photo and utf16_len(plain) > CAPTION_TEXT_MAX:
        raise ValueError(TEXT_TOO_LONG)
    return StaffMessageText(body, plain)


async def _personal_messages(
    session: AsyncSession, message: StaffMessageText, users: list[BotUser], *, shop_id: int | None,
    limit: int = FILLED_MESSAGE_LEN,
) -> dict[int, StaffMessageText]:
    """The message as each of these people gets it, with its variables filled."""
    bodies = await personal_bodies(
        session, message.body_html, [int(user.id) for user in users], shop_id=shop_id, limit=limit
    )
    return {user_id: StaffMessageText(body, html_visible_text(body).strip()) for user_id, body in bodies.items()}


def wrap_staff_dm(body_html: str, *, actor: str | None = None) -> str:
    # Telegram HTML has no <small>; use <i> for the actor line.
    head = "📩 <b>پیام پشتیبانی</b>"
    if actor:
        head += f"\n<i>از: {html.escape(str(actor)[:64])}</i>"
    return f"{head}\n\n{body_html}"


@keeps_sent
async def send_staff_dm(
    session: AsyncSession,
    user: BotUser,
    text: str,
    *,
    shop_id: int | None,
    actor: str | None = None,
    sender_tg: int | None = None,
    buttons: list[ButtonInput] | None = None,
    photo: AnswerUpload | None = None,
) -> None:
    """Send a scoped staff DM through the acting shop's bot (None = platform bot).

    Opens a ticket so the delivered message carries پاسخ / بستن like ticket notices. ``buttons`` (one
    to four, see ``message_buttons``) go above those two; they are checked before anything is stored,
    so a refused button leaves no ticket behind. «تمدید» renews the customer's most urgent service.
    With ``photo`` the message goes as its caption.
    """
    if user.is_blocked:
        raise ValueError("کاربر مسدود است — ابتدا مسدودی را بردارید")
    if not user.telegram_id:
        raise ValueError("شناسه تلگرام کاربر مشخص نیست")
    checked = staff_message_text(text, allow_links=await shop_may_link(session, shop_id), with_photo=photo is not None)
    extra_rows = await _dm_button_rows(session, user, shop_id, buttons)
    checked = (await _personal_messages(
        session, checked, [user], shop_id=shop_id, limit=CAPTION_TEXT_MAX if photo is not None else FILLED_MESSAGE_LEN
    ))[int(user.id)]
    payload = wrap_staff_dm(checked.body_html, actor=actor)

    from app.services.notifications import ticket_action_markup
    from app.services.reseller_bots import open_notify_bot_for_user
    from app.services.tickets import create_staff_outbound_ticket

    ticket = await create_staff_outbound_ticket(
        session,
        user_id=int(user.id),
        body=checked.plain,
        body_html=checked.body_html,
        sender_tg=int(sender_tg or 0),
        reseller_id=shop_id,
    )
    markup = ticket_action_markup(int(ticket.id))
    if extra_rows:
        markup = InlineKeyboardMarkup(inline_keyboard=[*extra_rows, *markup.inline_keyboard])

    bot, should_close = await open_notify_bot_for_user(session, user, shop_id=shop_id)
    chat_id = int(user.telegram_id)
    try:
        if photo is None:
            await bot.send_message(chat_id, payload, parse_mode="HTML", reply_markup=markup)
        else:
            await send_photo_message(
                bot, session, chat_id, caption=payload, photo=photo, markup=markup, ticket_id=int(ticket.id)
            )
    finally:
        if should_close:
            await bot.session.close()


async def _dm_button_rows(
    session: AsyncSession, user: BotUser, shop_id: int | None, buttons: list[ButtonInput] | None
) -> list[list[InlineKeyboardButton]]:
    if not buttons:
        return []
    service = pick_critical_service(await list_customer_services(session, int(user.id), shop_id))
    rules = ButtonRules(
        allow_links=await shop_may_link(session, shop_id),
        renew_service_id=int(service.id) if service is not None else None,
    )
    return build_keyboard(make_buttons(buttons, rules), await sender_screen_labels(session, shop_id))


def pick_critical_service(services: list[UserService]) -> UserService | None:
    """Soonest approx-expire service; else newest by id."""
    if not services:
        return None
    scored: list[tuple[float, int, UserService]] = []
    for svc in services:
        exp = approx_expire_at(svc, getattr(svc, "plan", None))
        ts = exp.timestamp() if exp is not None else float("inf")
        scored.append((ts, int(svc.id), svc))
    scored.sort(key=lambda t: (t[0], -t[1]))
    return scored[0][2]


@dataclass(frozen=True, slots=True)
class QuickRenewTarget:
    """The service quick renew would renew and the plan it renews with, for the confirm step."""

    service_id: int
    service_name: str
    plan_name: str
    days: int
    data_limit_gb: float | None


def can_quick_renew(service: UserService) -> bool:
    """Whether the quick renewal accepts this service; one without a sold plan is renewed from the edit window."""
    return not service.is_cancelled and service.plan is not None and not service.plan.is_trial


async def _quick_renew_service(
    session: AsyncSession, user: BotUser, *, service_id: int | None, shop_id: int | None
) -> tuple[UserService, Plan]:
    """The customer's critical (or given) service in ``shop_id`` and its renewable plan."""
    from app.services.bot_user_admin import get_owned_service

    by = await load_services_by_user_ids(session, [int(user.id)], shop_id=shop_id)
    services = [service for service in by.get(int(user.id), []) if not service.is_cancelled]
    if not services:
        raise ValueError("سرویسی برای تمدید نیست")

    target: UserService | None
    if service_id is not None:
        target = next((s for s in services if int(s.id) == int(service_id)), None)
        if target is None:
            raise ValueError("سرویس متعلق به این کاربر نیست")
    else:
        target = pick_critical_service(services)
    if target is None:
        raise ValueError("سرویس یافت نشد")

    # Re-load through ownership guard
    svc = await get_owned_service(
        session, bot_user_id=int(user.id), service_id=int(target.id), shop_id=shop_id
    )
    plan = None
    if svc.plan_id:
        plan = await session.get(Plan, int(svc.plan_id))
    if plan is None:
        raise ValueError("پلن سرویس مشخص نیست — از ویرایش کاربر تمدید کنید")
    if plan.is_trial:
        raise ValueError("پلن تست برای تمدید سریع مجاز نیست")
    return svc, plan


async def quick_renew_target(session: AsyncSession, user: BotUser, *, shop_id: int | None) -> QuickRenewTarget:
    """What quick renew would do, without touching the panel; the same rules as ``quick_renew_user``."""
    svc, plan = await _quick_renew_service(session, user, service_id=None, shop_id=shop_id)
    limit = plan.data_limit_gb
    return QuickRenewTarget(
        service_id=int(svc.id),
        service_name=(svc.pg_username or f"#{svc.id}").strip(),
        plan_name=(plan.name or "").strip(),
        days=int(plan.duration_days or 0),
        data_limit_gb=float(limit) if limit is not None else None,
    )


async def quick_renew_user(
    session: AsyncSession,
    user: BotUser,
    *,
    service_id: int | None = None,
    staff: dict | None = None,
    shop_id: int | None,
) -> tuple[UserService, str]:
    """Renew critical (or specified) service with its current plan. Returns (svc, label).

    Web callers must pass ``staff`` so PasarGuard users.update/reset_usage ACL applies.
    """
    from app.services.bot_user_admin import admin_renew_service

    svc, plan = await _quick_renew_service(session, user, service_id=service_id, shop_id=shop_id)
    await admin_renew_service(session, svc, plan=plan, staff=staff)
    label = (plan.name or svc.pg_username or f"#{svc.id}").strip()
    return svc, label


@keeps_sent
async def bulk_staff_dm(
    session: AsyncSession,
    users: Iterable[BotUser],
    text: str,
    *,
    shop_id: int | None,
    actor: str | None = None,
    sender_tg: int | None = None,
) -> dict[str, int]:
    """Send the same staff DM to many users (hard-capped)."""
    targets = [u for u in users if u and not u.is_blocked and u.telegram_id]
    if not targets:
        raise ValueError("گیرنده‌ای برای ارسال نیست")
    if len(targets) > MAX_BULK_RECIPIENTS:
        raise ValueError(f"حداکثر {to_fa_digits(MAX_BULK_RECIPIENTS)} گیرنده در هر ارسال")

    checked = staff_message_text(text, allow_links=await shop_may_link(session, shop_id))
    messages = await _personal_messages(session, checked, targets, shop_id=shop_id)
    from app.services.notifications import ticket_action_markup
    from app.services.reseller_bots import open_notify_bot_for_user
    from app.services.tickets import create_staff_outbound_ticket

    ok = 0
    fail = 0
    for u in targets:
        message = messages[int(u.id)]
        try:
            ticket = await create_staff_outbound_ticket(
                session,
                user_id=int(u.id),
                body=message.plain,
                body_html=message.body_html,
                sender_tg=int(sender_tg or 0),
                reseller_id=shop_id,
            )
            markup = ticket_action_markup(int(ticket.id))
            bot, should_close = await open_notify_bot_for_user(session, u, shop_id=shop_id)
            try:
                await bot.send_message(
                    int(u.telegram_id),
                    wrap_staff_dm(message.body_html, actor=actor),
                    parse_mode="HTML",
                    reply_markup=markup,
                )
                ok += 1
            finally:
                if should_close:
                    await bot.session.close()
        except Exception:
            logger.debug("bulk dm failed user=%s", getattr(u, "id", None), exc_info=True)
            fail += 1
        await asyncio.sleep(_BULK_SEND_DELAY)
    return {"ok": ok, "fail": fail, "total": len(targets)}
