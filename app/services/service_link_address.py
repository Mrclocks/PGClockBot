"""Keep the address of saved subscription links equal to the one the panel gives out today.

A saved link is an address (scheme, domain, port, path) and a token. The panel puts the current time in
the token, so it returns another link on every read while all earlier tokens keep working until the link
is revoked. Two links are therefore compared by address only, and a moved service keeps its own token.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

from sqlalchemy import Integer, Text, column, update, values
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.services.pasarguard import extract_sub_token, subscription_path_from_url, user_subscription_url

# The panel replaces "*" in the subscription domain with 16 random hex digits on every read.
_RANDOM_PART = re.compile(r"(?<![0-9a-f])[0-9a-f]{16}(?![0-9a-f])")


@dataclass(frozen=True, slots=True)
class LinkMove:
    """One service's saved link and the same link at the panel's current address."""

    service_id: int
    old_url: str = field(repr=False)
    new_url: str = field(repr=False)


def link_address(url: str | None) -> str | None:
    """``https://domain:port/path`` of a subscription link, without its token; None when it has none."""
    path = subscription_path_from_url(url)
    if not url or path is None:
        return None
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    return f"{parts.scheme}://{parts.netloc.lower()}{path}"


def _opens_from_outside(address: str) -> bool:
    """False for an address only the server's own network can open.

    Without a subscription domain on the panel its links fall back to PG_BASE_URL, which may be 127.0.0.1
    or a container name. Working links must never be moved there.
    """
    host = urlsplit(address).hostname or ""
    try:
        return not ipaddress.ip_address(host).is_private
    except ValueError:
        return "." in host


def link_at_panel_address(saved_url: str | None, record: Any) -> str | None:
    """The saved link moved to the address in the panel's record; None when it is already there."""
    saved = link_address(saved_url)
    token = extract_sub_token(saved_url)
    current = link_address(user_subscription_url(record if isinstance(record, dict) else None))
    if saved is None or token is None or current is None or not _opens_from_outside(current):
        return None
    if _RANDOM_PART.sub("*", saved) == _RANDOM_PART.sub("*", current):
        return None
    return f"{current}/{quote(token, safe='')}"


def link_moves(pairs: Sequence[tuple[UserService, Any]]) -> list[LinkMove]:
    """The services whose saved link is at another address than the panel record read for them."""
    moves = []
    for service, record in pairs:
        new_url = link_at_panel_address(service.subscription_url, record)
        if new_url is not None:
            moves.append(LinkMove(int(service.id), str(service.subscription_url), new_url))
    return moves


async def save_link_moves(session: AsyncSession, moves: Sequence[LinkMove]) -> int:
    """Save the moved links in one statement; returns the rows changed. The caller commits.

    A row is written only while it still holds the link that was compared: a link changed while the
    panel was being read (by the customer, staff or a renewal) is newer and stays.
    """
    if not moves:
        return 0
    rows = values(column("id", Integer), column("old_url", Text), column("new_url", Text), name="link_moves").data(
        [(move.service_id, move.old_url, move.new_url) for move in moves]
    )
    result = await session.execute(
        update(UserService)
        .where(UserService.id == rows.c.id, UserService.subscription_url == rows.c.old_url)
        .values(subscription_url=rows.c.new_url)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)
