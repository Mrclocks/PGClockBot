from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import Ticket, TicketMessage, TicketStatus
from app.services.numbers import to_fa_digits
from app.services.ticket_notices import retire_ticket_notices
from app.services.ticket_scope import ticket_shop_clause
from app.services.users import current_shop_reseller_id


async def create_ticket(
    session: AsyncSession,
    user_id: int,
    subject: str,
    body: str,
    sender_tg: int,
    *,
    reseller_id: int | None = None,
    category_id: int | None = None,
    attachment: TicketAttachment | None = None,
) -> Ticket:
    """Create a support ticket scoped to the current shop bot (or platform).

    ``category_id`` must already be checked against the desk (``ticket_categories.desk_category_id``).
    """
    shop_rid = reseller_id if reseller_id is not None else current_shop_reseller_id()
    ticket = Ticket(
        user_id=user_id,
        subject=subject[:250],
        category_id=category_id,
        status=TicketStatus.OPEN.value,
        reseller_id=int(shop_rid) if shop_rid else None,
    )
    session.add(ticket)
    await session.flush()
    session.add(
        TicketMessage(
            ticket_id=ticket.id,
            sender_id=sender_tg,
            is_staff=False,
            body=body,
            **attachment_columns(attachment),
        )
    )
    await session.commit()
    await session.refresh(ticket)
    return ticket


@dataclass(frozen=True, slots=True)
class TicketAttachment:
    """A customer's photo or file: the Telegram file id of the desk's bot, never the file itself."""

    file_id: str
    kind: str
    name: str | None
    size: int


def attachment_columns(attachment: TicketAttachment | None) -> dict[str, object]:
    if attachment is None:
        return {}
    return {
        "attachment_file_id": attachment.file_id[:255], "attachment_kind": attachment.kind,
        "attachment_name": (attachment.name or "")[:128] or None, "attachment_size": int(attachment.size),
    }


STAFF_OUTBOUND_SUBJECT = "پیام پشتیبانی"
# The bot shows a customer's own newest tickets.
CUSTOMER_TICKETS = 50


async def create_staff_outbound_ticket(
    session: AsyncSession,
    *,
    user_id: int,
    body: str,
    sender_tg: int,
    reseller_id: int | None,
    subject: str = STAFF_OUTBOUND_SUBJECT,
    body_html: str | None = None,
) -> Ticket:
    """Open a ticket from a staff DM so the customer can reply/close inline.

    ``reseller_id`` is taken from the acting shop scope (``None`` = platform),
    never from ambient shop context — callers already resolved the target shop.
    """
    ticket = Ticket(
        user_id=int(user_id),
        subject=(subject or STAFF_OUTBOUND_SUBJECT)[:250],
        status=TicketStatus.ANSWERED.value,
        reseller_id=int(reseller_id) if reseller_id is not None else None,
    )
    session.add(ticket)
    await session.flush()
    session.add(
        TicketMessage(
            ticket_id=ticket.id,
            sender_id=int(sender_tg),
            is_staff=True,
            body=body,
            body_html=body_html,
        )
    )
    await session.commit()
    await session.refresh(ticket)
    return ticket


async def reply_ticket(
    session: AsyncSession,
    ticket: Ticket,
    body: str,
    sender_tg: int,
    *,
    is_staff: bool,
    attachment: TicketAttachment | None = None,
) -> Ticket:
    await add_reply(session, ticket, body, sender_tg, is_staff=is_staff, attachment=attachment)
    return ticket


async def add_reply(
    session: AsyncSession,
    ticket: Ticket,
    body: str,
    sender_tg: int,
    *,
    is_staff: bool,
    attachment: TicketAttachment | None = None,
    body_html: str | None = None,
) -> TicketMessage:
    """Save a reply and move the ticket to whoever must answer next; returns the saved message."""
    if ticket.status == TicketStatus.CLOSED.value:
        raise ValueError("تیکت بسته شده است")
    message = TicketMessage(
        ticket_id=ticket.id,
        sender_id=sender_tg,
        is_staff=is_staff,
        body=body,
        body_html=body_html,
        **attachment_columns(attachment),
    )
    session.add(message)
    ticket.status = TicketStatus.ANSWERED.value if is_staff else TicketStatus.OPEN.value
    await session.commit()
    await session.refresh(ticket)
    return message


async def record_delivery(
    session: AsyncSession, message_id: int, customer_message_id: int, *, attachment: TicketAttachment | None = None
) -> None:
    """Remember where a staff answer reached the customer, and the file it carried when it was uploaded."""
    values: dict[str, object] = {"customer_message_id": int(customer_message_id)}
    if attachment is not None:
        values.update(attachment_columns(attachment))
    await session.execute(
        update(TicketMessage).where(TicketMessage.id == int(message_id))
        .values(**values).execution_options(synchronize_session=False)
    )
    await session.commit()


async def close_ticket(session: AsyncSession, ticket: Ticket) -> Ticket:
    """Close the ticket, then remove its staff notices (after the commit, never inside it)."""
    ticket.status = TicketStatus.CLOSED.value
    await session.commit()
    await session.refresh(ticket)
    await retire_ticket_notices(session, ticket)
    return ticket


async def list_user_tickets(
    session: AsyncSession,
    user_id: int,
    *,
    reseller_id: int | None = None,
) -> list[Ticket]:
    """List tickets for a user, scoped to current shop (or platform when reseller_id is None)."""
    from app.services.users import current_shop_reseller_id

    rid = reseller_id if reseller_id is not None else current_shop_reseller_id()
    q = select(Ticket).where(Ticket.user_id == user_id)
    if rid:
        q = q.where(Ticket.reseller_id == int(rid))
    else:
        q = q.where(Ticket.reseller_id.is_(None))
    result = await session.execute(q.order_by(Ticket.id.desc()).limit(CUSTOMER_TICKETS))
    return list(result.scalars().all())


async def get_ticket(session: AsyncSession, ticket_id: int) -> Ticket | None:
    """The ticket with its messages as they are now, even when this session loaded it before."""
    result = await session.execute(
        select(Ticket)
        .where(Ticket.id == ticket_id)
        .options(selectinload(Ticket.messages))
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def list_open_tickets(
    session: AsyncSession,
    limit: int = 50,
    *,
    platform_only: bool = False,
    reseller_id: int | None = None,
) -> list[Ticket]:
    """List open tickets scoped by the shop stamped on each ticket."""
    base = Ticket.status != TicketStatus.CLOSED.value
    if platform_only:
        q = select(Ticket).where(base, ticket_shop_clause(None))
    elif reseller_id is not None:
        q = select(Ticket).where(base, ticket_shop_clause(reseller_id))
    else:
        # No scope given means the platform's own tickets, never every shop's.
        q = select(Ticket).where(base, ticket_shop_clause(None))
    result = await session.execute(q.order_by(Ticket.id.desc()).limit(limit))
    return list(result.scalars().all())


NOTE_MAX = 2000


def staff_side_label(message: TicketMessage) -> str:
    """Who wrote a message, as staff see it; an internal note is marked so it is never mistaken for a reply."""
    if message.is_internal:
        return "📝 یادداشت داخلی"
    return "پشتیبانی" if message.is_staff else "کاربر"


def customer_visible(messages: Iterable[TicketMessage]) -> list[TicketMessage]:
    """The messages a customer may see: never a staff internal note."""
    return [message for message in messages if not message.is_internal]


async def add_internal_note(session: AsyncSession, ticket: Ticket, body: str, sender_tg: int) -> TicketMessage:
    """A staff-only note on the ticket; the status and the customer are left untouched."""
    text = (body or "").replace("\r\n", "\n").strip()
    if not text:
        raise ValueError("متن یادداشت خالی است")
    if len(text) > NOTE_MAX:
        raise ValueError(f"یادداشت حداکثر {to_fa_digits(NOTE_MAX)} حرف است")
    note = TicketMessage(ticket_id=int(ticket.id), sender_id=int(sender_tg), is_staff=True, is_internal=True, body=text)
    session.add(note)
    # Keep updated_at: a note is not a change the customer or the reopen window should see.
    await session.execute(
        update(Ticket).where(Ticket.id == int(ticket.id)).values(updated_at=Ticket.updated_at)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return note
