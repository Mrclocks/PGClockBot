"""Several requests to a representative decided at once, each by the same rules as one alone."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import child_application_decisions as decisions
from app.services.db_safe import rollback_quiet

logger = logging.getLogger(__name__)

APPROVE, REJECT = "approve", "reject"
ACTIONS = (APPROVE, REJECT)
# One page of the list. Every approval waits for the panel.
REQUESTS_MAX = 20
FAILED = "انجام نشد؛ چند لحظه بعد دوباره تلاش کنید"


@dataclass(frozen=True, slots=True)
class BulkResult:
    """``problem`` is why the first of the ``failed`` ones was not decided; the panel has yet to answer ``applying`` ones."""

    done: int
    applying: int
    failed: int
    problem: str = ""


async def decide_requests(
    session: AsyncSession, staff: Mapping[str, Any] | None, request_ids: Sequence[int], action: str, *, reviewer_tg: int
) -> BulkResult:
    """Approve or reject requests to the signed-in representative; one that fails does not stop the others.

    One whose approval costs the representative money is refused here: that amount is agreed to one by one.
    """
    if action not in ACTIONS:
        raise ValueError("عملیات نامعتبر")
    if len(request_ids) > REQUESTS_MAX:
        raise ValueError("هر بار حداکثر ۲۰ درخواست را انتخاب کنید")
    done = applying = 0
    problems: list[str] = []
    for request_id in request_ids:
        try:
            if action == APPROVE:
                decided = await decisions.approve(session, staff, request_id, expected_amount=0, reviewer_tg=reviewer_tg)
                if not decided.is_done:
                    applying += 1
                    continue
            else:
                await decisions.reject(session, staff, request_id, reviewer_tg=reviewer_tg)
            done += 1
        except PermissionError:
            raise
        except ValueError as exc:
            await rollback_quiet(session)
            problems.append(str(exc))
        except Exception:
            logger.exception("deciding sub-representative request=%s among several failed", request_id)
            await rollback_quiet(session)
            problems.append(FAILED)
    return BulkResult(done, applying, len(problems), problems[0] if problems else "")
