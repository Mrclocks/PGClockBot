"""Scheduler job: whatever a representative family still waits for, and children of stopped representatives."""

from __future__ import annotations

import logging
from datetime import timedelta

from app.db.session import SessionLocal
from app.services.child_application_decisions import settle_applications
from app.services.pasarguard import get_pg
from app.services.period_refills import finish_pending_refills
from app.services.representative_access import settle_logins
from app.services.representative_cascade import settle_children
from app.services.representative_child_period import tell_ended_children
from app.services.representative_creation import finish_pending_children
from app.services.representative_creation_rights import settle_creation_rights
from app.services.representative_limits import push_pending_limits
from app.services.representative_role_follow import follow_parent_roles

logger = logging.getLogger(__name__)

# A change is pushed by the request that made it; this pass repeats only what that request left behind.
PUSH_AFTER = timedelta(minutes=2)


async def run_representative_families() -> None:
    """One pass; each part is independent and every row keeps its state for the next run."""
    try:
        await finish_pending_children(SessionLocal, get_pg())
    except Exception:
        logger.exception("pending sub-representatives pass failed")
    try:
        # After the creations: what a request waited for may just have been settled.
        await settle_applications(SessionLocal)
    except Exception:
        logger.exception("sub-representative requests pass failed")
    try:
        await settle_creation_rights(SessionLocal, get_pg())
    except Exception:
        logger.exception("representative creation rights pass failed")
    try:
        await push_pending_limits(SessionLocal, get_pg(), older_than=PUSH_AFTER)
    except Exception:
        logger.exception("representative limits pass failed")
    try:
        await finish_pending_refills(SessionLocal, get_pg())
    except Exception:
        logger.exception("period refills pass failed")
    try:
        await tell_ended_children(SessionLocal)
    except Exception:
        logger.exception("ended sub-representatives pass failed")
    try:
        await settle_logins(SessionLocal)
    except Exception:
        logger.exception("representative login pass failed")
    try:
        changed = await settle_children(SessionLocal)
    except Exception:
        logger.exception("representative cascade pass failed")
        return
    if changed:
        logger.info("sub-representatives settled with their parents: %s", changed)


async def run_representative_roles() -> None:
    """Sub-representatives whose PasarGuard role reaches further than their representative's, also after a change on the panel."""
    try:
        async with SessionLocal() as session:
            moved = await follow_parent_roles(session, get_pg())
    except Exception:
        logger.exception("representative roles pass failed")
        return
    if moved:
        logger.info("sub-representatives moved to a narrower role: %s", moved)
