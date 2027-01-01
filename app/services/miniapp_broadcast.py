"""Group messages from the Mini App: who can get one, sending it through the shared queue, and what became of each.

A platform message and a shop's go through the web panel's own queues with their limits. The phone sends a text, a photo
and buttons that open screens of the bot to one ready-made group; links, a later time and extra filters stay in the web
panel. The photo is uploaded first and waits in the tenant's own folder under a name only its sender was given.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BroadcastLog
from app.services.action_reasons import log_reasoned_action_as
from app.services.broadcast import list_broadcast_history
from app.services.broadcast_audience import GROUPS, count_audience, make_spec, segments_for, stored_label
from app.services.broadcast_changes import queue_delete, reachable_counts
from app.services.broadcast_media import BroadcastMedia, check_media_upload, stored_path, write_upload
from app.services.broadcast_queue import (
    ACTIVE_STATUSES,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_LABELS,
    BroadcastRequest,
    cancel_broadcast,
    queue_broadcast,
)
from app.services.campaigns import RECIPIENT_LIMIT
from app.services.gift_codes import utc
from app.services.group_message_text import readable_text
from app.services.guide_media import KIND_PHOTO
from app.services.message_buttons import (
    BUTTONS_MAX,
    ButtonInput,
    broadcast_buttons,
    sender_miniapp_url,
    sender_screen_labels,
    target_options,
)
from app.services.miniapp_staff import MiniStaff
from app.services.miniapp_staff_actor import desk_staff
from app.services.miniapp_store import BROADCAST_PERMISSION
from app.services.notifications import actor_label_from_staff
from app.services.shop_broadcast import SHOP_NO_BOT_MESSAGE, queue_shop_broadcast, shop_can_send_broadcast
from app.services.staff_action_claims import ClaimedAction, run_once
from app.services.staff_audit import actor_from_staff

HISTORY_SHOWN = 30
TEXT_SHOWN = 1000
NOT_A_PHOTO = "فقط عکس (JPG، PNG یا WebP) تا ۱۰ مگابایت فرستاده می‌شود"
PHOTO_GONE = "عکس پیدا نشد؛ دوباره انتخابش کنید"
BAD_BUTTON = "این دکمه برای پیام گروهی شما نیست"
_TONES = {STATUS_FAILED: "danger", STATUS_CANCELLED: "danger", **dict.fromkeys(ACTIVE_STATUSES, "warn")}


def _words_of(row: BroadcastLog) -> str:
    """The message as the customer reads it, without tags."""
    return readable_text(row)[:TEXT_SHOWN]


def _item(row: BroadcastLog, reachable: int) -> dict[str, Any]:
    return {
        "id": int(row.id), "text": _words_of(row), "audience": stored_label(row.audience_spec, row.audience, shop_id=row.shop_id),
        "status": STATUS_LABELS.get(row.status, row.status), "tone": _TONES.get(row.status, ""), "active": row.status in ACTIVE_STATUSES,
        # In how many chats it can still be taken back.
        "reachable": reachable,
        "total": int(row.total or 0), "sent": int(row.ok_count or 0), "failed": int(row.fail_count or 0),
        "created_at": utc(row.created_at).isoformat() if row.created_at else None,
        "send_after": utc(row.send_after).isoformat() if row.send_after else None,
    }


async def _why_closed(session: AsyncSession, who: MiniStaff) -> str:
    if who.shop_id is None or await shop_can_send_broadcast(session, shop_id=who.shop_id):
        return ""
    return SHOP_NO_BOT_MESSAGE


async def broadcasts_page(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    who.require(BROADCAST_PERMISSION)
    names = dict(GROUPS)
    history = await list_broadcast_history(session, limit=HISTORY_SHOWN, shop_id=who.shop_id)
    reachable = await reachable_counts(session, history)
    return {
        "items": [_item(row, reachable.get(int(row.id), 0)) for row in history],
        "segments": [
            {"id": s.key, "label": s.label, "hint": s.hint, "days": s.days, "group": names.get(s.group, "")}
            for s in segments_for(who.shop_id)
        ],
        "buttons": [{"id": key, "label": label} for key, label in await _button_choices(session, who.shop_id)],
        "buttons_max": BUTTONS_MAX,
        "closed": await _why_closed(session, who),
    }


async def _button_choices(session: AsyncSession, shop_id: int | None) -> list[tuple[str, str]]:
    """The buttons the phone offers: screens of the sender's bot and its Mini App, never a link."""
    labels = await sender_screen_labels(session, shop_id)
    has_miniapp = bool(await sender_miniapp_url(session, shop_id))
    return target_options(renew=False, links=False, labels=labels, miniapp=has_miniapp)


async def store_photo(session: AsyncSession, who: MiniStaff, data: bytes | None) -> str:
    """Keep the photo of a message that is about to be sent; returns the name to send it with."""
    who.require(BROADCAST_PERMISSION)
    try:
        kind, _extension = check_media_upload(data or b"")
    except ValueError:
        raise ValueError(NOT_A_PHOTO) from None
    if kind != KIND_PHOTO:
        raise ValueError(NOT_A_PHOTO)
    # Only reads happened; end the transaction before the disk is written.
    await session.commit()
    media = await asyncio.to_thread(write_upload, data, shop_id=who.shop_id)
    return str(media.file_name)


async def _stored_photo(name: str, shop_id: int | None) -> BroadcastMedia | None:
    """The waiting photo, looked up only in the sender's own folder."""
    if not name:
        return None
    if name.endswith(".mp4") or await asyncio.to_thread(stored_path, name, shop_id=shop_id) is None:
        raise ValueError(PHOTO_GONE)
    return BroadcastMedia(kind=KIND_PHOTO, file_name=name)


async def _stored_buttons(session: AsyncSession, keys: tuple[str, ...], shop_id: int | None) -> str | None:
    if not keys:
        return None
    offered = {key for key, _label in await _button_choices(session, shop_id)}
    if not offered.issuperset(keys):
        raise ValueError(BAD_BUTTON)
    return await broadcast_buttons(session, [ButtonInput(key) for key in keys], shop_id=shop_id)


async def audience_size(session: AsyncSession, who: MiniStaff, segment: str) -> int:
    """How many people the message would reach now."""
    who.require(BROADCAST_PERMISSION)
    count = await count_audience(session, make_spec(segment, shop_id=who.shop_id), shop_id=who.shop_id)
    return count if who.shop_id is None else min(count, RECIPIENT_LIMIT)


@dataclass(frozen=True, slots=True)
class PhoneMessage:
    """One message as the phone composed it: ``photo`` is a name from ``store_photo``, ``buttons`` are screen keys."""

    text: str
    segment: str
    buttons: tuple[str, ...] = ()
    photo: str = ""


async def send_broadcast(session: AsyncSession, who: MiniStaff, message: PhoneMessage, *, request_key: str) -> bool:
    """Queue one message; the worker sends it. False when this window already queued it."""
    who.require(BROADCAST_PERMISSION)
    staff = await desk_staff(session, who)
    spec = make_spec(message.segment, shop_id=who.shop_id)
    label = actor_label_from_staff(staff)

    async def queue() -> int:
        # Checked here and not before the claim: a repeat comes after its photo may already have gone out.
        buttons = await _stored_buttons(session, message.buttons, who.shop_id)
        media = await _stored_photo(message.photo, who.shop_id)
        if who.shop_id is None:
            log = await queue_broadcast(
                session, text=message.text, audience=spec, created_by=label,
                request=BroadcastRequest(token=request_key, buttons=buttons, media=media),
            )
        else:
            log = await queue_shop_broadcast(
                session, shop_id=who.shop_id, text=message.text, created_by=label, request_key=request_key, audience=spec,
                buttons=buttons, media=media,
            )
        return int(log.id)

    return await run_once(
        session, actor_from_staff(staff, shop_id=who.shop_id), ClaimedAction("broadcast_send", "broadcast", None, spec.segment),
        request_key=request_key, work=queue,
    )


async def stop_broadcast(session: AsyncSession, who: MiniStaff, broadcast_id: int) -> bool:
    """Stop a message that is still going out; what was sent stays. False when it is no longer active."""
    who.require(BROADCAST_PERMISSION)
    staff = await desk_staff(session, who)
    stopped = await cancel_broadcast(session, int(broadcast_id), shop_id=who.shop_id)
    if stopped:
        await log_reasoned_action_as(
            session, actor_from_staff(staff, shop_id=who.shop_id), action="broadcast_cancel", target_type="broadcast",
            target_id=int(broadcast_id), reason="",
        )
    return stopped


async def take_back_broadcast(session: AsyncSession, who: MiniStaff, broadcast_id: int) -> int:
    """Remove a sent message from the chats it reached; returns how many chats the worker will go through."""
    who.require(BROADCAST_PERMISSION)
    staff = await desk_staff(session, who)
    change = await queue_delete(
        session, int(broadcast_id), shop_id=who.shop_id, created_by=actor_label_from_staff(staff)
    )
    total = int(change.total)
    await log_reasoned_action_as(
        session, actor_from_staff(staff, shop_id=who.shop_id), action="broadcast_take_back", target_type="broadcast",
        target_id=int(broadcast_id), reason="",
    )
    return total
