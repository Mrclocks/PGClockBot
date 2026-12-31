"""«ریست کاربران تست»: let one group of a shop's trial takers take a trial now, in a single step.

A group is every trial taker of the shop, the ones who bought, or the ones who never bought. A reset lifts the
wait and gives one trial back where all were used. It reaches customers who could take none otherwise: not
blocked, with no trial of this shop still running, and not refused by the shop's own rules (its customers, while
the trial is closed to them). Orders and services stay.

The reset is one ``UPDATE`` bounded by the number the staff member confirmed, so a customer who became ready
after the page was drawn is never reset without being counted, and a repeated submit deletes nothing more.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, cast

from sqlalchemy import and_, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import BotUser, TrialClaim
from app.services.staff_audit import actor_from_staff, add_staff_action
from app.services.trial_quota import TrialRules, reopen_trials, resettable_clause, trial_rules, trial_shop_key
from app.services.trial_state import is_buyer_clause
from app.services.trial_users import FILTER_LABELS, trial_orders_subquery
from app.services.users import get_all_settings

RetrialGroup = Literal["all", "buyers", "non_buyers"]
RETRIAL_GROUPS: tuple[RetrialGroup, ...] = ("all", "buyers", "non_buyers")
# The confirmed count travels in a form field; anything outside the column range is refused.
MAX_CONFIRMED = 2**31 - 1


@dataclass(frozen=True, slots=True)
class RetrialGroupCount:
    """One group as the page shows it: how many took the trial, and how many a reset would reach now."""

    key: RetrialGroup
    label: str
    trials: int
    ready: int
    is_closed: bool = False  # the shop gives no trial to its customers, so a reset would do nothing


def parse_group(raw: str) -> RetrialGroup:
    if raw in RETRIAL_GROUPS:
        return cast(RetrialGroup, raw)
    raise ValueError("گروه کاربران نامعتبر است")


def parse_confirmed(raw: object) -> int:
    """The count shown in the confirm dialog; a reset never reaches more customers than this."""
    text = str(raw or "").strip()
    if not (text.isascii() and text.isdigit()) or len(text) > 10:
        raise ValueError("تعداد تأییدشده نامعتبر است؛ صفحه را تازه کنید")
    value = int(text)
    if not 0 < value <= MAX_CONFIRMED:
        raise ValueError("تعداد تأییدشده نامعتبر است؛ صفحه را تازه کنید")
    return value


async def _shop_rules(session: AsyncSession, shop_id: int | None) -> TrialRules:
    return trial_rules(await get_all_settings(session, reseller_id=shop_id))


def _group_clause(group: RetrialGroup, shop_id: int | None, user_column) -> ColumnElement[bool]:
    if group == "buyers":
        return is_buyer_clause(shop_id, user_column)
    if group == "non_buyers":
        return ~is_buyer_clause(shop_id, user_column)
    return literal(True)


async def retrial_group_counts(
    session: AsyncSession, *, shop_id: int | None, now: datetime | None = None
) -> tuple[RetrialGroupCount, ...]:
    """Trial takers and ready customers of every group, in one aggregate query."""
    now = now or datetime.now(timezone.utc)
    trials = trial_orders_subquery(shop_id)
    buyer = is_buyer_clause(shop_id, trials.c.user_id)
    rules = await _shop_rules(session, shop_id)
    ready = resettable_clause(shop_id, trials.c.user_id, rules, now)
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(buyer),
                func.count().filter(ready),
                func.count().filter(and_(ready, buyer)),
            )
            .select_from(trials)
            .join(BotUser, BotUser.id == trials.c.user_id)
        )
    ).one()
    total, buyers, ready_total, ready_buyers = (int(value or 0) for value in row)
    counts = {
        "all": (total, ready_total),
        "buyers": (buyers, ready_buyers),
        "non_buyers": (total - buyers, ready_total - ready_buyers),
    }
    return tuple(
        RetrialGroupCount(
            key=key, label=FILTER_LABELS[key], trials=counts[key][0], ready=counts[key][1],
            is_closed=key == "buyers" and not rules.is_open_to_customers,
        )
        for key in RETRIAL_GROUPS
    )


async def reset_trial_group(
    session: AsyncSession,
    *,
    staff: dict,
    shop_id: int | None,
    group: RetrialGroup,
    confirmed: int,
    now: datetime | None = None,
) -> int:
    """Let at most ``confirmed`` ready customers of ``group`` take a trial again; returns how many were reset."""
    now = now or datetime.now(timezone.utc)
    rules = await _shop_rules(session, shop_id)
    trials = trial_orders_subquery(shop_id)
    targets = (
        select(TrialClaim.id)
        .join(trials, trials.c.user_id == TrialClaim.user_id)
        .join(BotUser, BotUser.id == TrialClaim.user_id)
        .where(
            TrialClaim.shop_key == trial_shop_key(shop_id),
            resettable_clause(shop_id, BotUser.id, rules, now),
            _group_clause(group, shop_id, TrialClaim.user_id),
        )
        .order_by(TrialClaim.id)
        .limit(confirmed)
    )
    reset = await reopen_trials(session, targets.scalar_subquery(), rules, now)
    if reset:
        add_staff_action(
            session, actor_from_staff(staff, shop_id=shop_id), action="trial_reset", target_type="customer",
            target_id=None, reason=f"{reset} کاربر · {FILTER_LABELS[group]}",
        )
    await session.commit()
    return reset
