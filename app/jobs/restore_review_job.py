"""Look at a restored database until it matches the panel; one file check when no restore waits."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.restore_review import review_waiting

logger = logging.getLogger(__name__)


async def run_restore_review() -> None:
    if not review_waiting():
        return
    # Loaded only after a restore: these modules bring the whole representative side with them.
    from app.services.pasarguard import get_pg
    from app.services.restore_decisions import run_review

    try:
        async with SessionLocal() as session:
            await run_review(session, get_pg())
    except Exception:
        logger.exception("restore review failed; the next run tries again")
