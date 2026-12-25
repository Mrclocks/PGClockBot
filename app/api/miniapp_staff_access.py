"""Shared by the staff routes of the Mini App: who is calling, and how a refusal reads on the phone.

Everyone is resolved from Telegram's signed launch data and the verified Mini App. A route that changes something asks
for ``fresh``: such a change is accepted only shortly after the window was opened.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.db_safe import rollback_quiet
from app.services.miniapp_auth import ERROR_HEADER, assert_recent_launch, load_mini_user
from app.services.miniapp_customers import NotInShop
from app.services.miniapp_shop import mini_scope
from app.services.miniapp_staff import MiniStaff, StaffDenied, mini_staff
from app.services.pasarguard import PasarGuardError
from app.services.redact import user_safe_error
from app.services.shop_scope import ShopScopeError
from app.services.staff_action_claims import UnknownOutcome, is_certain_refusal

logger = logging.getLogger(__name__)

ID_MAX = 2**31 - 1
NOT_FOUND = "پیدا نشد"
FAILED = "انجام نشد؛ دوباره تلاش کنید"


async def staff_member(session: AsyncSession, request: Request, *, fresh: bool = False) -> MiniStaff:
    user = await load_mini_user(session, request)
    if fresh:
        assert_recent_launch(request)
    try:
        return await mini_staff(session, user, mini_scope(request))
    except StaffDenied as exc:
        raise HTTPException(403, str(exc)) from None


def valid_id(value: int) -> int:
    if not 0 < value <= ID_MAX:
        raise HTTPException(404, NOT_FOUND)
    return value


@asynccontextmanager
async def staff_errors(session: AsyncSession, what: str) -> AsyncIterator[None]:
    """Turn a refusal of a service into its answer; the detail of anything unexpected stays in the log."""
    try:
        yield
    except HTTPException:
        raise
    except (StaffDenied, PermissionError) as exc:
        await rollback_quiet(session)
        raise HTTPException(403, str(exc)) from None
    except (NotInShop, ShopScopeError):
        await rollback_quiet(session)
        raise HTTPException(404, NOT_FOUND) from None
    except UnknownOutcome as exc:
        raise HTTPException(502, str(exc), headers={ERROR_HEADER: "unknown_outcome"}) from None
    except (ValueError, PasarGuardError) as exc:
        await rollback_quiet(session)
        raise HTTPException(400 if is_certain_refusal(exc) else 502, user_safe_error(exc, fallback=FAILED)) from None
    except Exception:
        logger.exception("mini app staff action failed: %s", what)
        await rollback_quiet(session)
        raise HTTPException(500, FAILED) from None
