"""Renewing a subscription from its edit window: the new volume and days, and the usage back to zero when asked.

The two are separate writes on the panel, each with its own hold and charge; volume the edit has just sold is not sold
again by the reset. When the first is saved and the second
is refused, staff are told exactly that, so nobody pays for or repeats the part that is already done.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerCharge
from app.services.action_reasons import log_reasoned_action
from app.services.db_safe import rollback_quiet
from app.services.payg_gate import charged_note, reset_and_charges
from app.services.pg_access import staff_user_actions
from app.services.pg_action_errors import PANEL_FAILURES, panel_error_text
from app.services.pg_quota import assert_can_mutate_owned_users
from app.services.pg_user_write import PgUserSaved, edit_pg_user

logger = logging.getLogger(__name__)

RESET_FIELD = "reset_usage"
RESET_DENIED = "اجازهٔ صفر کردن مصرف را ندارید"
RENEWAL_REASON = "تمدید اشتراک از پنجرهٔ ویرایش"


@dataclass(frozen=True, slots=True)
class PgUserRenewed:
    saved: PgUserSaved
    is_reset: bool = False
    reset_charges: tuple[ResellerCharge, ...] = ()
    # Why the usage stayed as it was although staff asked for it; the edit itself is saved.
    reset_error: str = ""

    @property
    def message(self) -> str:
        name, charged = self.saved.username, charged_note([*self.saved.charges, *self.reset_charges])
        if self.is_reset:
            done = f"{name} ویرایش و مصرفش صفر شد" if self.saved.is_changed else f"مصرف {name} صفر شد"
            return f"{done}{charged}"
        return f"{name} ویرایش شد{charged}" if self.saved.is_changed else f"{name}: چیزی تغییر نکرد"


async def reset_after_edit(
    session: AsyncSession, client: Any, staff: dict, user_id: int, *, limit_before: int
) -> tuple[list[ResellerCharge], str]:
    """Put the usage back to zero; returns what it cost and the safe words of a refusal, ``""`` when it is done."""
    try:
        await assert_can_mutate_owned_users(staff, session=session)
        _answer, charges = await reset_and_charges(
            session, staff, pg=client, pg_user_id=user_id, now_ts=int(time.time()), limit_before=limit_before
        )
    except PANEL_FAILURES as exc:
        # The hold and the charge were settled where they were made.
        await rollback_quiet(session)
        logger.warning("usage reset after an edit failed user_id=%s", user_id, exc_info=True)
        return [], panel_error_text(exc)
    await log_reasoned_action(
        session, staff, action="pg_user_reset_usage", target_type="pg_user", target_id=user_id, reason=RENEWAL_REASON
    )
    return charges, ""


async def renew_pg_user(
    session: AsyncSession, client: Any, staff: dict, current: Mapping[str, Any], form: Mapping[str, Any],
    *, group_ids: Iterable[int] = (),
) -> PgUserRenewed:
    """Save the edit form on ``current``, a user the caller has checked to be within the person's reach."""
    wants_reset = str(form.get(RESET_FIELD) or "") == "1"
    if wants_reset and not staff_user_actions(staff)["reset_usage"]:
        raise ValueError(RESET_DENIED)
    saved = await edit_pg_user(session, client, staff, current, form, group_ids=group_ids)
    if not wants_reset:
        return PgUserRenewed(saved)
    charges, error = await reset_after_edit(
        session, client, staff, int(current["id"]), limit_before=int(current.get("data_limit") or 0)
    )
    return PgUserRenewed(saved, is_reset=not error, reset_charges=tuple(charges), reset_error=error)
