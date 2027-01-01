"""Telegram proxy (MTProto) links PasarGuard 6 publishes for a service, apart from its subscription link.

They are read from the same public page data a customer's browser gets, so the panel's own settings decide whether
there is anything to show. An older panel never lists one.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from app.services.pasarguard import PasarGuardError, extract_sub_token, get_pg

logger = logging.getLogger(__name__)

READ_TIMEOUT_SEC = 5.0
# One button each; a customer needs a few alternatives, not every host.
MAX_PROXIES = 8
SHARE_PAGE = "https://t.me/proxy"
_SERVER = re.compile(r"[A-Za-z0-9.:-]{1,253}")
_SECRET = re.compile(r"[A-Za-z0-9_=-]{16,512}")


def _share_link(raw: object) -> str | None:
    """``tg://proxy?…`` as the ``https://t.me/proxy`` page every client opens; ``None`` for anything else."""
    if not isinstance(raw, str) or not raw.startswith("tg://proxy?"):
        return None
    query = parse_qs(urlsplit(raw.strip()).query)
    server, port, secret = (query.get(name, [""])[0] for name in ("server", "port", "secret"))
    if not _SERVER.fullmatch(server) or not _SECRET.fullmatch(secret):
        return None
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        return None
    return f"{SHARE_PAGE}?{urlencode({'server': server, 'port': port, 'secret': secret})}"


def telegram_proxy_links(page: Any) -> tuple[str, ...]:
    """The proxy links in a subscription page's data, checked and rebuilt, each once and in the panel's order."""
    body = page.get("body") if isinstance(page, dict) else None
    links = body.get("links") if isinstance(body, dict) else None
    if not isinstance(links, list):
        return ()
    found = (_share_link(link) for link in links)
    return tuple(dict.fromkeys(link for link in found if link))[:MAX_PROXIES]


async def service_telegram_proxies(subscription_url: str | None) -> tuple[str, ...]:
    """What the panel offers this service now; a panel that does not answer offers nothing."""
    token = extract_sub_token(subscription_url)
    if not token:
        return ()
    call = get_pg().subscription_page(token, subscription_url=subscription_url)
    try:
        return telegram_proxy_links(await asyncio.wait_for(call, timeout=READ_TIMEOUT_SEC))
    # ValueError: an answer that says it is JSON and is not.
    except (asyncio.TimeoutError, httpx.HTTPError, PasarGuardError, ValueError) as exc:
        # The request's address carries the subscription token, so only the kind of failure is logged.
        logger.warning("telegram proxy links are not available: %s", type(exc).__name__)
        return ()
