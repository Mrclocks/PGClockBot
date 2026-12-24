"""The numbers of the page frame (bell, unread tickets, waiting work), read once per request and cached briefly.

``require_staff`` calls ``attach_sidebar_counts`` for every page; a page that lists the work itself calls
``refresh_work_counts`` so its menu shows the same number as its rows.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.db_safe import rollback_quiet
from app.services.nav_work_counts import NO_WORK, WorkCounts, read_work_counts
from app.services.panel_inbox import sidebar_inbox_count
from app.services.panel_sidebar_cache import (
    invalidate_sidebar_counts,
    peek_sidebar_counts,
    peek_work_counts,
    sidebar_cache_key,
    store_sidebar_counts,
)
from app.services.panel_tickets import should_skip_unread_count, sidebar_unread_count

logger = logging.getLogger(__name__)

_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _attach(request: Any, unread: int, inbox_count: int, work: WorkCounts) -> None:
    request.state.panel_tickets_unread = unread
    request.state.panel_inbox_count = inbox_count
    request.state.panel_cancel_alert = work.cancellations > 0
    request.state.panel_work_counts = work


async def attach_sidebar_counts(session: AsyncSession, request: Any, staff: dict[str, Any]) -> None:
    """Put the counts on ``request.state``; zeros where no menu is drawn or the counts cannot be read."""
    key = sidebar_cache_key(staff)
    if request.method not in _READ_METHODS:
        # The answer to a decision is a fresh page: it must not repeat the number from before the decision.
        invalidate_sidebar_counts(key)
    if should_skip_unread_count(request.url.path, request.method):
        _attach(request, 0, 0, NO_WORK)
        return
    cached = peek_sidebar_counts(key)
    if cached is not None:
        _attach(request, cached[0], cached[1], peek_work_counts(key))
        return
    try:
        unread = await sidebar_unread_count(session, staff)
        inbox_count = await sidebar_inbox_count(session, request, staff)
        work = await read_work_counts(session, staff)
    except Exception:  # the frame's numbers are optional; the page itself must still open
        logger.warning("sidebar counts could not be read", exc_info=True)
        await rollback_quiet(session)
        _attach(request, 0, 0, NO_WORK)
        return
    store_sidebar_counts(key, unread, inbox_count, work.cancellations > 0, work=work)
    _attach(request, unread, inbox_count, work)


async def refresh_work_counts(session: AsyncSession, request: Any, staff: dict[str, Any]) -> None:
    """Read the waiting work again for a page that lists it, so the menu and the rows agree."""
    try:
        work = await read_work_counts(session, staff)
    except Exception:  # keep the cached number; the page's own rows are already right
        logger.warning("waiting work could not be read again", exc_info=True)
        await rollback_quiet(session)
        return
    unread = getattr(request.state, "panel_tickets_unread", 0)
    inbox_count = getattr(request.state, "panel_inbox_count", 0)
    store_sidebar_counts(sidebar_cache_key(staff), unread, inbox_count, work.cancellations > 0, work=work)
    _attach(request, unread, inbox_count, work)
