"""Channel pages: the platform owner's (``/channels``) and a shop's (``/shop-channels``), one set of routes.

The owner's page is guarded by ``require_admin``; a shop's by the ``channel_posts`` permission and the shop
resolved from the session, never from a form field. The page lists the tenant's channels, publishes a post with
buttons, puts buttons under a post already in a channel, and lists recent posts with their counts; each channel
and each post has a detail page (``channel_detail_pages``). Telegram is called through the tenant's own bot, after
the database work of the request is committed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from urllib.parse import quote

from aiogram import Bot
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.api.broadcast_pages import MAX_BODY_BYTES, MEDIA_FIELD, TOO_LARGE, staff_actor
from app.db.models import ChannelPost, ShopChannel
from app.services.authz import authz_from_staff, can_shop
from app.services.bot_links import resolve_shop_bot_username
from app.services.broadcast_media import CAPTION_MAX, MAX_UPLOAD_BYTES, delete_upload, write_upload
from app.services.broadcast_schedule import day_choices, schedule_label, send_time_from_form
from app.services.broadcast_test_send import checked_test_media, tenant_bot
from app.services.channel_post_stats import EMPTY_STATS, list_posts, post_stats
from app.services.channel_posts import (
    STATUS_SCHEDULED,
    KIND_LABELS,
    STATUS_LABELS as POST_STATUS_LABELS,
    PostMedia,
    PublishRequest,
    attach_buttons,
    clean_post_text,
    effective_status,
    new_request_key,
    publish_post,
)
from app.services.marketing_nav import PLATFORM_CHANNELS_PATH, SHOP_CHANNELS_PATH
from app.services.message_buttons import broadcast_buttons, buttons_form_context, form_inputs
from app.services.redact import user_safe_error
from app.services.security_policy import content_length_ok
from app.services.shop_channels import (
    CHANNEL_PERMISSION,
    STATUS_ACTIVE,
    STATUS_LABELS,
    link_matches,
    list_channels,
    parse_post_link,
    post_link,
    LINK_NOT_UNDERSTOOD,
)
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
from app.services.shop_broadcast import SHOP_NO_BOT_MESSAGE

TEMPLATE = "channels.html"
HISTORY_SHOWN = 30
# Telegram shows no premium emoji in a post a bot sends to a channel; staff are told so after publishing.
PREMIUM_EMOJI_TAG = "<tg-emoji"
NOT_A_CHANNEL_LINK = "این لینک مال هیچ‌کدام از کانال‌های متصل نیست"

BotOpener = Callable[[AsyncSession, int | None], AbstractAsyncContextManager[Bot | None]]


@dataclass(frozen=True, slots=True)
class ChannelPage:
    """Which tenant a request works in (``shop_id`` None = the platform) and the page path."""

    shop_id: int | None
    path: str

    @property
    def is_platform(self) -> bool:
        return self.shop_id is None


def platform_channel_page(_staff: dict) -> ChannelPage:
    return ChannelPage(None, PLATFORM_CHANNELS_PATH)


def shop_channel_page(staff: dict) -> ChannelPage:
    """``channel_posts`` permission plus a concrete shop id, the same rule as the marketing list entry."""
    if not can_shop(authz_from_staff(staff), CHANNEL_PERMISSION):
        raise HTTPException(403)
    try:
        scope = resolve_shop_scope_id(staff)
    except ShopScopeError as exc:
        raise HTTPException(403) from exc
    if scope is None:
        raise HTTPException(403)
    return ChannelPage(int(scope), SHOP_CHANNELS_PATH)


def redirect(target: str, *, ok: str = "", err: str = "") -> RedirectResponse:
    key, text = ("ok", ok) if ok else ("err", err)
    query = f"?{key}={quote(text, safe='')}" if text else ""
    return RedirectResponse(target + query, status_code=303)


def post_row(post: ChannelPost, channels: Mapping[int, ShopChannel], counts: Mapping[int, object]) -> dict[str, object]:
    """What one history row shows."""
    channel = channels.get(int(post.channel_id))
    status = effective_status(post)
    return {
        "post": post,
        "channel": channel,
        "status": status,
        "status_label": POST_STATUS_LABELS.get(status, status),
        "kind_label": KIND_LABELS.get(post.kind, post.kind),
        "stats": counts.get(int(post.id), EMPTY_STATS),
        "link": post_link(channel, post.message_id) if channel else None,
        "scheduled_for": schedule_label(post.send_after) if status == STATUS_SCHEDULED and post.send_after else "",
    }


async def history_rows(
    session: AsyncSession, page: ChannelPage, channels: list[ShopChannel], *, channel_id: int | None = None
) -> list[dict[str, object]]:
    posts = await list_posts(session, page.shop_id, channel_id=channel_id, limit=HISTORY_SHOWN)
    counts = await post_stats(session, page.shop_id, [int(p.id) for p in posts])
    by_id = {int(c.id): c for c in channels}
    return [post_row(p, by_id, counts) for p in posts]


async def page_context(session: AsyncSession, page: ChannelPage) -> dict[str, object]:
    channels = await list_channels(session, page.shop_id)
    return {
        **(await buttons_form_context(session, page.shop_id)),
        "page_path": page.path,
        "is_platform": page.is_platform,
        "channels": channels,
        "active_channels": [c for c in channels if c.status == STATUS_ACTIVE],
        "channel_status_labels": STATUS_LABELS,
        "history": await history_rows(session, page, channels),
        "bot_username": await resolve_shop_bot_username(session, shop_owner_id=page.shop_id),
        "caption_max": CAPTION_MAX,
        "send_days": day_choices(),
        "request_token": new_request_key(),
    }


async def media_from_form(form: Mapping, page: ChannelPage, *, keep: bool) -> PostMedia | None:
    """The chosen photo or video, checked; kept in memory for a post sent now, stored on disk (``keep``) for a
    scheduled one. ``None`` when none is chosen."""
    upload = form.get(MEDIA_FIELD)
    if not isinstance(upload, UploadFile) or not upload.filename:
        return None
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        return None
    media = checked_test_media(data)
    if keep:
        stored = await asyncio.to_thread(write_upload, data, shop_id=page.shop_id)
        return PostMedia(kind=stored.kind, file_name=stored.file_name)
    return PostMedia(kind=media.kind, data=media.data, extension=media.extension)


def form_channel_id(form: Mapping) -> int:
    raw = str(form.get("channel_id") or "").strip()
    if not raw.isdigit() or len(raw) > 12:
        raise ValueError("کانال را انتخاب کنید")
    return int(raw)


async def publish_from_form(
    session: AsyncSession, page: ChannelPage, form: Mapping, *, actor: str, open_bot: BotOpener
) -> ChannelPost:
    send_after = send_time_from_form(form)
    media = await media_from_form(form, page, keep=send_after is not None)
    try:
        request = PublishRequest(
            channel_id=form_channel_id(form),
            text=clean_post_text(form.get("text"), with_media=media is not None),
            buttons=await broadcast_buttons(session, form_inputs(form), shop_id=page.shop_id),
            media=media,
            request_key=str(form.get("request_token") or ""),
            created_by=actor,
            send_after=send_after,
        )
        async with open_bot(session, page.shop_id) as bot:
            if bot is None:
                raise ValueError(SHOP_NO_BOT_MESSAGE)
            return await publish_post(session, bot, shop_id=page.shop_id, request=request)
    except ValueError:
        if media is not None and media.file_name:
            await asyncio.to_thread(delete_upload, media.file_name, shop_id=page.shop_id)
        raise


async def attach_from_form(
    session: AsyncSession, page: ChannelPage, form: Mapping, *, actor: str, open_bot: BotOpener
) -> ChannelPost:
    ref = parse_post_link(str(form.get("post_link") or ""))
    if ref is None:
        raise ValueError(LINK_NOT_UNDERSTOOD)
    channel = next((c for c in await list_channels(session, page.shop_id) if link_matches(c, ref)), None)
    if channel is None:
        raise ValueError(NOT_A_CHANNEL_LINK)
    buttons = await broadcast_buttons(session, form_inputs(form), shop_id=page.shop_id)
    async with open_bot(session, page.shop_id) as bot:
        if bot is None:
            raise ValueError(SHOP_NO_BOT_MESSAGE)
        return await attach_buttons(
            session, bot, shop_id=page.shop_id, channel_id=int(channel.id), message_id=ref.message_id, buttons=buttons,
            created_by=actor,
        )


def register_channel_routes(
    app: FastAPI,
    *,
    resolve: Callable[[dict], ChannelPage],
    path: str,
    guard: Callable,
    render: Callable,
    get_db: Callable,
    open_bot: BotOpener = tenant_bot,
) -> None:
    """The list page and its two forms for one tenant kind; ``guard`` authenticates, ``resolve`` scopes (or 403)."""

    @app.get(path)
    async def channels_page(request: Request, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)) -> Response:
        page = resolve(staff)
        context = await page_context(session, page)
        return render(
            request,
            TEMPLATE,
            {
                **context,
                "staff": staff,
                "flash_ok": request.query_params.get("ok"),
                "flash_err": request.query_params.get("err"),
            },
        )

    @app.post(f"{path}/publish")
    async def channels_publish(request: Request, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)) -> Response:
        page = resolve(staff)
        if not content_length_ok(request.headers.get("content-length"), MAX_BODY_BYTES):
            return redirect(page.path, err=TOO_LARGE)
        try:
            post = await publish_from_form(session, page, await request.form(), actor=staff_actor(staff), open_bot=open_bot)
        except ValueError as exc:
            await session.rollback()
            return redirect(page.path, err=user_safe_error(exc))
        done = "پست زمان‌بندی شد و در زمان انتخاب‌شده منتشر می‌شود" if post.status == STATUS_SCHEDULED else "پست با دکمه‌هایش در کانال منتشر شد"
        if PREMIUM_EMOJI_TAG in (post.text or ""):
            done += "؛ ایموجی‌های پریمیوم در کانال نمایش داده نمی‌شوند (برای حفظشان از ربات با «ارسال با فوروارد» منتشر کنید)"
        return redirect(f"{page.path}/posts/{post.id}", ok=done)

    @app.post(f"{path}/attach")
    async def channels_attach(request: Request, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)) -> Response:
        page = resolve(staff)
        try:
            post = await attach_from_form(session, page, await request.form(), actor=staff_actor(staff), open_bot=open_bot)
        except ValueError as exc:
            await session.rollback()
            return redirect(page.path, err=user_safe_error(exc))
        return redirect(f"{page.path}/posts/{post.id}", ok="دکمه‌ها زیر پست قرار گرفتند")
