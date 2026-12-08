"""Detail pages of the channel pages: one channel (the bot's rights, approval, automatic buttons, its posts,
removal) and one post (what it brought, its buttons, forgetting it).

Every route reads the channel or post within the tenant ``resolve`` gives, so another tenant's id is a 404.
Telegram is called through the tenant's own bot; reads and claims are committed before the call.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

from aiogram.exceptions import TelegramAPIError
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.channel_pages import BotOpener, ChannelPage, history_rows, post_row, redirect
from app.services.broadcast_test_send import tenant_bot
from app.services.channel_post_schedule import cancel_scheduled
from app.services.channel_post_stats import forget_post, post_stats
from app.services.channel_posts import change_post_buttons, get_post
from app.services.message_buttons import broadcast_buttons, buttons_form_context, form_inputs, stored_inputs
from app.services.redact import user_safe_error
from app.services.shop_broadcast import SHOP_NO_BOT_MESSAGE
from app.services.shop_channels import (
    MODE_HINTS,
    MODE_LABELS,
    STATUS_LABELS,
    apply_rights,
    channel_info,
    channel_link,
    get_channel,
    list_channels,
    read_bot_rights,
    remove_channel,
    set_auto_buttons,
    set_button_mode,
)

logger = logging.getLogger(__name__)

CHANNEL_TEMPLATE = "channel_detail.html"
POST_TEMPLATE = "channel_post.html"
TELEGRAM_BUSY = "پاسخ تلگرام نرسید؛ چند لحظه بعد دوباره امتحان کنید"


def _initial(stored: str | None) -> list[dict[str, str]]:
    """Saved buttons as the rows the web editor starts with."""
    return [
        {"target": i.target, "label": i.label, "url": i.url, "style": i.style, "plan": i.plan} for i in stored_inputs(stored)
    ]


async def _channel_or_404(session: AsyncSession, page: ChannelPage, channel_id: int):
    channel = await get_channel(session, page.shop_id, channel_id)
    if channel is None:
        raise HTTPException(404)
    return channel


async def _post_or_404(session: AsyncSession, page: ChannelPage, post_id: int):
    post = await get_post(session, page.shop_id, post_id)
    if post is None:
        raise HTTPException(404)
    return post


async def recheck_channel(session: AsyncSession, page: ChannelPage, channel_id: int, open_bot: BotOpener) -> Response:
    """Read the bot's rights again; staff asking here also approve a channel waiting for approval."""
    channel = await _channel_or_404(session, page, channel_id)
    back, chat_id = f"{page.path}/{channel.id}", int(channel.chat_id)
    await session.commit()
    async with open_bot(session, page.shop_id) as bot:
        if bot is None:
            return redirect(back, err=SHOP_NO_BOT_MESSAGE)
        try:
            rights = await read_bot_rights(bot, chat_id)
            chat = await bot.get_chat(chat_id) if rights.is_admin else None
        except TelegramAPIError:
            logger.warning("channel %s rights not read", chat_id, exc_info=True)
            return redirect(back, err=TELEGRAM_BUSY)
    try:
        await apply_rights(session, channel, rights, approve=True, info=channel_info(chat) if chat else None)
    except ValueError as exc:
        return redirect(back, err=user_safe_error(exc))
    return redirect(back, ok="دسترسی ربات به‌روز شد و کانال فعال است")


async def save_auto_buttons(session: AsyncSession, page: ChannelPage, channel_id: int, form: Mapping) -> Response:
    channel = await _channel_or_404(session, page, channel_id)
    back = f"{page.path}/{channel.id}"
    enabled = str(form.get("auto_enabled") or "") in {"1", "on", "true"}
    try:
        buttons = await broadcast_buttons(session, form_inputs(form), shop_id=page.shop_id)
        await set_auto_buttons(session, page.shop_id, int(channel.id), enabled=enabled, buttons=buttons)
    except ValueError as exc:
        await session.rollback()
        return redirect(back, err=user_safe_error(exc))
    return redirect(back, ok="دکمهٔ خودکار ذخیره شد" if enabled else "دکمهٔ خودکار خاموش است")


async def save_button_mode(session: AsyncSession, page: ChannelPage, channel_id: int, form: Mapping) -> Response:
    channel = await _channel_or_404(session, page, channel_id)
    back = f"{page.path}/{channel.id}"
    mode = str(form.get("button_mode") or "")
    try:
        await set_button_mode(session, page.shop_id, int(channel.id), mode)
    except ValueError as exc:
        return redirect(back, err=user_safe_error(exc))
    return redirect(back, ok=f"حالت دکمه‌ها: {MODE_LABELS[mode]}؛ برای پست‌های بعدی")


async def remove_and_leave(session: AsyncSession, page: ChannelPage, channel_id: int, open_bot: BotOpener) -> Response:
    chat_id = await remove_channel(session, page.shop_id, channel_id)
    if chat_id is None:
        raise HTTPException(404)
    async with open_bot(session, page.shop_id) as bot:
        if bot is not None:
            try:
                await bot.leave_chat(chat_id)
            except TelegramAPIError:
                logger.info("bot did not leave channel %s", chat_id, exc_info=True)
    return redirect(page.path, ok="کانال حذف شد و ربات از آن خارج شد")


async def change_buttons(
    session: AsyncSession, page: ChannelPage, post_id: int, buttons: str | None, open_bot: BotOpener
) -> Response:
    back = f"{page.path}/posts/{post_id}"
    async with open_bot(session, page.shop_id) as bot:
        if bot is None:
            return redirect(back, err=SHOP_NO_BOT_MESSAGE)
        try:
            await change_post_buttons(session, bot, shop_id=page.shop_id, post_id=post_id, buttons=buttons)
        except ValueError as exc:
            await session.rollback()
            return redirect(back, err=user_safe_error(exc))
    return redirect(back, ok="دکمه‌های پست عوض شد" if buttons else "دکمه‌ها از پست برداشته شد")


async def save_post_buttons(
    session: AsyncSession, page: ChannelPage, post_id: int, form: Mapping, open_bot: BotOpener
) -> Response:
    post = await _post_or_404(session, page, post_id)
    back = f"{page.path}/posts/{post.id}"
    try:
        buttons = await broadcast_buttons(session, form_inputs(form), shop_id=page.shop_id)
    except ValueError as exc:
        return redirect(back, err=user_safe_error(exc))
    if not buttons:
        return redirect(back, err="دست‌کم یک دکمه انتخاب کنید؛ برای برداشتن همه از «⋯» استفاده کنید")
    return await change_buttons(session, page, int(post.id), buttons, open_bot)


async def channel_context(session: AsyncSession, page: ChannelPage, channel_id: int) -> dict[str, object]:
    channel = await _channel_or_404(session, page, channel_id)
    channels = await list_channels(session, page.shop_id)
    return {
        **(await buttons_form_context(session, page.shop_id)),
        "page_path": page.path,
        "channel": channel,
        "channel_url": channel_link(channel),
        "status_label": STATUS_LABELS.get(channel.status, channel.status),
        "mode_labels": MODE_LABELS,
        "mode_hints": MODE_HINTS,
        "auto_initial": _initial(channel.auto_buttons),
        "history": await history_rows(session, page, channels, channel_id=int(channel.id)),
    }


async def post_context(session: AsyncSession, page: ChannelPage, post_id: int) -> dict[str, object]:
    post = await _post_or_404(session, page, post_id)
    channels = await list_channels(session, page.shop_id)
    counts = await post_stats(session, page.shop_id, [int(post.id)])
    return {
        **(await buttons_form_context(session, page.shop_id)),
        "page_path": page.path,
        "row": post_row(post, {int(c.id): c for c in channels}, counts),
        "initial_buttons": _initial(post.buttons),
    }


def _flash(request: Request) -> dict[str, object]:
    return {"flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err")}


def register_channel_detail_routes(
    app: FastAPI,
    *,
    resolve: Callable[[dict], ChannelPage],
    path: str,
    guard: Callable,
    render: Callable,
    get_db: Callable,
    open_bot: BotOpener = tenant_bot,
) -> None:
    @app.get(f"{path}/{{channel_id:int}}")
    async def channel_detail(
        request: Request, channel_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        context = await channel_context(session, resolve(staff), channel_id)
        return render(request, CHANNEL_TEMPLATE, {**context, "staff": staff, **_flash(request)})

    @app.post(f"{path}/{{channel_id:int}}/recheck")
    async def channel_recheck(channel_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)) -> Response:
        return await recheck_channel(session, resolve(staff), channel_id, open_bot)

    @app.post(f"{path}/{{channel_id:int}}/auto")
    async def channel_auto(
        request: Request, channel_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        page = resolve(staff)
        return await save_auto_buttons(session, page, channel_id, await request.form())

    @app.post(f"{path}/{{channel_id:int}}/mode")
    async def channel_mode(
        request: Request, channel_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        page = resolve(staff)
        return await save_button_mode(session, page, channel_id, await request.form())

    @app.post(f"{path}/{{channel_id:int}}/remove")
    async def channel_remove(channel_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)) -> Response:
        return await remove_and_leave(session, resolve(staff), channel_id, open_bot)

    @app.get(f"{path}/posts/{{post_id:int}}")
    async def channel_post_detail(
        request: Request, post_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        context = await post_context(session, resolve(staff), post_id)
        return render(request, POST_TEMPLATE, {**context, "staff": staff, **_flash(request)})

    @app.post(f"{path}/posts/{{post_id:int}}/buttons")
    async def channel_post_buttons(
        request: Request, post_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        page = resolve(staff)
        return await save_post_buttons(session, page, post_id, await request.form(), open_bot)

    @app.post(f"{path}/posts/{{post_id:int}}/clear")
    async def channel_post_clear(post_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)) -> Response:
        page = resolve(staff)
        post = await _post_or_404(session, page, post_id)
        return await change_buttons(session, page, int(post.id), None, open_bot)

    @app.post(f"{path}/posts/{{post_id:int}}/cancel")
    async def channel_post_cancel(post_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)) -> Response:
        page = resolve(staff)
        post = await _post_or_404(session, page, post_id)
        back = f"{page.path}/posts/{post.id}"
        if not await cancel_scheduled(session, page.shop_id, int(post.id)):
            return redirect(back, err="این پست دیگر در صف نیست؛ یا منتشر شده یا قبلاً لغو شده است")
        return redirect(back, ok="انتشار این پست لغو شد")

    @app.post(f"{path}/posts/{{post_id:int}}/forget")
    async def channel_post_forget(post_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)) -> Response:
        page = resolve(staff)
        if not await forget_post(session, page.shop_id, post_id):
            raise HTTPException(404)
        return redirect(page.path, ok="از تاریخچه حذف شد؛ پست در کانال همان‌طور می‌ماند")
