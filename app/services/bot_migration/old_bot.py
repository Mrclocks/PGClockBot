"""Ask Telegram whether the old bot still receives updates, so two bots never serve the same customers.

A webhook at another address than this install's own belongs to the old bot. A bot that polls
cannot be seen this way; for it the export's own note or the operator's word counts.
"""

from __future__ import annotations

import logging

import httpx

from app.config import get_settings
from app.services.outbound_proxy import ProxyRoute, route_http_client
from app.services.setup_wizard import telegram_webhook_endpoint

logger = logging.getLogger(__name__)

CHECK_TIMEOUT_SEC = 10.0


async def old_bot_listens(token: str) -> bool:
    """True only when Telegram says so; an unreachable Telegram must not block a move that was confirmed."""
    if not token:
        return False
    try:
        async with route_http_client(ProxyRoute.TELEGRAM, timeout=CHECK_TIMEOUT_SEC) as client:
            answer = (await client.get(f"https://api.telegram.org/bot{token}/getWebhookInfo")).json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        # The request URL carries the token, so only the error type is logged.
        logger.warning("could not ask Telegram about the old bot: %s", type(exc).__name__)
        return False
    info = answer.get("result") if isinstance(answer, dict) else None
    address = str(info.get("url") or "") if isinstance(info, dict) else ""
    return bool(address) and address != _own_webhook()


def _own_webhook() -> str:
    settings = get_settings()
    return telegram_webhook_endpoint(settings.webhook_url, settings.webhook_path)[2]
