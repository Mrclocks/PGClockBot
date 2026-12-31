"""Run the review after a restore and carry out what the owner decided.

The review file remembers what was put back, what is still open and what was answered, so a restart in
the middle goes on where it stopped. When nothing is left to ask the review ends and work starts again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.pg_admin_subscription import get_subscription, restore_subscription_access
from app.services.plan_links import relink_by_name, switch_off_links
from app.services.representative_rebuild import rebuild_representative
from app.services.restore_carry import carry_facts, close_orders
from app.services.restore_compare import ENDED, MISSING, OPEN_WORK, OTHER_PANEL, PLANS, PanelUnreadable, compare
from app.services.restore_facts import FINISHED_WORK
from app.services.restore_review import drop_review, read_review, save_review

logger = logging.getLogger(__name__)

GRACE = timedelta(days=3)
ALREADY_ANSWERED = "این مورد قبلاً تعیین تکلیف شده است"
UNKNOWN_CHOICE = "انتخاب نامعتبر است"
PANEL_KEY = f"{OTHER_PANEL}:"
# One process serves the panel and the jobs; two runs at once would only repeat each other's panel calls.
_turn = asyncio.Lock()


async def _refresh(session: AsyncSession, pg: Any, review: dict[str, Any]) -> bool:
    """Put the facts back once, then look at the panel again; True when nothing is left to decide."""
    if "carried" not in review:
        review["carried"] = (await carry_facts(session, review.get("facts"))).as_dict()
        save_review(review)
    answered = set(review.get("answered") or [])
    try:
        found = await compare(session, pg, review.get("facts"), is_panel_accepted=PANEL_KEY in answered)
    except PanelUnreadable:
        logger.warning("restore review: the panel did not answer", exc_info=True)
        review["panel_down"] = True
        save_review(review)
        return False
    begun = [item for item in review.get("questions") or [] if item["key"] in (review.get("begun") or [])]
    questions = {item["key"]: item for item in [*begun, *(q.as_dict() for q in found)] if item["key"] not in answered}
    review.update(questions=list(questions.values()), panel_down=False)
    save_review(review)
    return not questions


async def run_review(session: AsyncSession, pg: Any) -> bool:
    """One look; True when the review is over (or there was none)."""
    async with _turn:
        review = read_review()
        if review is None:
            return True
        if not await _refresh(session, pg, review):
            return False
        drop_review()
        logger.warning("restore review finished: the restored data matches the panel, work starts again")
        return True


async def ask_again_on_new_panel(*, old_address: str, new_address: str) -> None:
    """Answers were about the panel the bot talked to until now; another address is looked at from the start."""
    if old_address == new_address:
        return
    async with _turn:
        review = read_review()
        if review:
            review.update(answered=[], begun=[], questions=[], panel_down=False)
            save_review(review)


async def end_review(session: AsyncSession) -> None:
    """The owner starts work with whatever is still open; what the live database knew is still put back."""
    async with _turn:
        review = read_review()
        if review is not None and "carried" not in review:
            await carry_facts(session, review.get("facts"))
        drop_review()
    logger.warning("restore review ended by the owner")


async def _rebuild(session: AsyncSession, pg: Any, question: dict[str, Any]) -> None:
    await rebuild_representative(session, pg, question["name"])


async def _keep(session: AsyncSession, pg: Any, question: dict[str, Any]) -> None:
    """Nothing to write: the owner knows about it."""


async def _grace(session: AsyncSession, pg: Any, question: dict[str, Any]) -> None:
    sub = await get_subscription(session, question["name"])
    if sub is not None:
        sub.expires_at, sub.warn_sent_at = datetime.now(timezone.utc) + GRACE, None
        await restore_subscription_access(session, sub, commit=True)


async def _cut(session: AsyncSession, pg: Any, question: dict[str, Any]) -> None:
    """A period that is due ends by itself once jobs run; one recorded as ended is cut again by the same job."""
    sub = await get_subscription(session, question["name"])
    if sub is not None and sub.access_status == "expired":
        sub.expired_at, sub.access_pending = sub.expired_at or datetime.now(timezone.utc), True
        await session.commit()


async def _close_work(session: AsyncSession, pg: Any, question: dict[str, Any]) -> None:
    for table, work in FINISHED_WORK.items():
        ids = [row_id for name, row_id in question["rows"] if name == table]
        if not ids:
            continue
        if table == "orders":
            await close_orders(session, ids)
        else:
            await session.execute(
                update(work.model).where(work.model.id.in_(ids)).values(status=work.states[0]),
                execution_options={"synchronize_session": False},
            )
    await session.commit()


async def _relink_plans(session: AsyncSession, pg: Any, question: dict[str, Any]) -> None:
    await relink_by_name(session, pg, question["rows"])


async def _switch_off_plans(session: AsyncSession, pg: Any, question: dict[str, Any]) -> None:
    await switch_off_links(session, question["rows"])


Action = Callable[[AsyncSession, Any, dict[str, Any]], Awaitable[None]]
CHOICES: dict[tuple[str, str], Action] = {
    (MISSING, "rebuild"): _rebuild,
    (MISSING, "keep"): _keep,
    (ENDED, "grace"): _grace,
    (ENDED, "cut"): _cut,
    (OPEN_WORK, "done"): _close_work,
    (OPEN_WORK, "again"): _keep,
    (OTHER_PANEL, "accept"): _keep,
    (PLANS, "relink"): _relink_plans,
    (PLANS, "off"): _switch_off_plans,
    (PLANS, "keep"): _keep,
}


async def decide(session: AsyncSession, pg: Any, key: str, choice: str) -> bool:
    """Carry out one answer; True when it was the last one and the review is over.

    The question is noted as begun first: a rebuild that stopped half-way leaves an admin on the panel,
    so the comparison alone would no longer ask about it.
    """
    async with _turn:
        review = read_review()
        question = next((q for q in (review or {}).get("questions") or [] if q["key"] == key), None)
        if review is None or question is None:
            raise ValueError(ALREADY_ANSWERED)
        action = CHOICES.get((question["kind"], choice))
        if action is None:
            raise ValueError(UNKNOWN_CHOICE)
        review["begun"] = sorted({*(review.get("begun") or []), key})
        save_review(review)
        await action(session, pg, question)
        review["answered"] = sorted({*(review.get("answered") or []), key})
        review["questions"] = [q for q in review["questions"] if q["key"] != key]
        save_review(review)
        if key == PANEL_KEY and not await _refresh(session, pg, review):
            # What the other panel lacks was not asked before the owner said it is the right one.
            return False
        if review["questions"] or review.get("panel_down"):
            return False
        drop_review()
        logger.warning("restore review finished: every question was answered, work starts again")
        return True
