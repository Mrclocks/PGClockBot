"""Registers the channel pages for the platform owner (``/channels``) and for a shop (``/shop-channels``)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI

from app.api.channel_detail_pages import register_channel_detail_routes
from app.api.channel_pages import BotOpener, platform_channel_page, register_channel_routes, shop_channel_page
from app.services.broadcast_test_send import tenant_bot
from app.services.marketing_nav import PLATFORM_CHANNELS_PATH, SHOP_CHANNELS_PATH


def register_channel_pages(
    app: FastAPI,
    *,
    render: Callable,
    require_admin: Callable,
    require_staff: Callable,
    get_db: Callable,
    open_bot: BotOpener = tenant_bot,
) -> None:
    for path, resolve, guard in (
        (PLATFORM_CHANNELS_PATH, platform_channel_page, require_admin),
        (SHOP_CHANNELS_PATH, shop_channel_page, require_staff),
    ):
        options = {"resolve": resolve, "path": path, "guard": guard, "render": render, "get_db": get_db, "open_bot": open_bot}
        register_channel_routes(app, **options)
        register_channel_detail_routes(app, **options)
