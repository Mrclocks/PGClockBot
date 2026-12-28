"""What a usage-billed representative used and paid: hour by hour for a day, day by day for a month, and by whom.

The figures come from the billing ledger, so they are what was really taken from the wallet. The
users who use the most come from the panel; when it does not answer they are left out.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import BigInteger, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerBillingTransaction, ResellerProfile
from app.services.billing import GB, KIND_CHARGE, KIND_CHARGE_REFUND, KIND_USAGE, payg_available_balance, shop_bills_usage
from app.services.dashboard_trend import TEHRAN, WEEKDAYS_FA
from app.services.finance_charts import CHART_RANGES, Series, day_series
from app.services.formatting import format_bytes
from app.services.numbers import to_fa_digits
from app.services.payg_forgive import Unbilled, panel_counter, unbilled_usage
from app.services.payg_usage_cap import SUGGESTED_GB, CapView, cap_view
from app.services.pasarguard import PasarGuardError
from app.services.payg_runway import runway_of

logger = logging.getLogger(__name__)

HOURS_SHOWN = 24
DAYS_READ = 2 * max(CHART_RANGES)
TOP_USERS = 10
TOP_CACHE_SECONDS = 60.0
NOT_PAYG = "این نماینده مصرفی نیست"
RANGE_NAMES = {HOURS_SHOWN: "۲۴ ساعت اخیر", 7: "۷ روز اخیر", 30: "۳۰ روز اخیر"}


@dataclass(frozen=True, slots=True)
class Spent:
    """Toman taken from the wallet and the traffic it paid for."""

    amount: int = 0
    traffic: int = 0


@dataclass(frozen=True, slots=True)
class HourSpent:
    label: str
    amount: int
    traffic: int


@dataclass(frozen=True, slots=True)
class TopUser:
    username: str
    used: int


@dataclass(frozen=True, slots=True)
class UsageReport:
    # Keyed by the number of points: 24 hours, 7 and 30 days.
    charts: dict[int, Series]
    totals: dict[int, Spent]
    balance: int
    bills_usage: bool
    time_left: str | None
    # ``None``: the panel did not answer.
    top_users: list[TopUser] | None
    # The cap the representative chose; ``None`` where one cannot be used.
    cap: CapView | None = None
    # Used but not paid for, because the wallet was empty.
    unbilled: Unbilled | None = None

    @property
    def hours(self) -> list[HourSpent]:
        """The hours in which something was used, newest first."""
        days = self.charts[HOURS_SHOWN]["days"]
        return [HourSpent(one["weekday"], one["value"], one["extra"]) for one in reversed(days) if one["value"] or one["extra"]]


def _paid_traffic():
    """Bytes a usage row paid for. A row the wallet paid only in part still names all it was asked for."""
    tx = ResellerBillingTransaction
    asked = func.coalesce(tx.bytes_delta, 0)
    paid = cast(-tx.amount, BigInteger) * GB / func.nullif(tx.rate_per_gb, 0)
    return case((tx.kind == KIND_USAGE, func.least(asked, func.coalesce(paid, asked))), else_=0)


async def _spent_by_hour(session: AsyncSession, shop_id: int, since: datetime) -> dict[datetime, Spent]:
    """Net cost and paid traffic per Tehran hour, keyed by its (naive) local start."""
    tx = ResellerBillingTransaction
    hour = func.date_trunc("hour", func.timezone(TEHRAN.key, tx.created_at)).label("hour")
    rows = await session.execute(
        select(hour, func.sum(-tx.amount), func.sum(_paid_traffic())).where(
            tx.reseller_user_id == int(shop_id), tx.kind.in_((KIND_USAGE, KIND_CHARGE, KIND_CHARGE_REFUND)), tx.created_at >= since,
        ).group_by("hour")
    )
    # A refund of an earlier charge can outweigh an hour's costs; a bar never goes below zero.
    return {at: Spent(max(0, int(amount or 0)), int(traffic or 0)) for at, amount, traffic in rows}


def _hour_series(spent: Mapping[datetime, Spent], this_hour: datetime) -> Series:
    starts = [this_hour - timedelta(hours=back) for back in range(2 * HOURS_SHOWN - 1, -1, -1)]
    values = [spent.get(start, Spent()) for start in starts]
    labels = [(start.isoformat(), to_fa_digits(f"{start:%H}:00")) for start in starts[-HOURS_SHOWN:]]
    return day_series([one.amount for one in values], [one.traffic for one in values], HOURS_SHOWN, labels)


def _day_series_of(spent: Mapping[datetime, Spent], today: datetime) -> dict[int, Series]:
    amounts, traffic = [0] * DAYS_READ, [0] * DAYS_READ
    for hour, one in spent.items():
        index = DAYS_READ - 1 - (today.date() - hour.date()).days
        if 0 <= index < DAYS_READ:
            amounts[index] += one.amount
            traffic[index] += one.traffic
    longest = max(CHART_RANGES)
    dates = [today.date() - timedelta(days=back) for back in range(longest - 1, -1, -1)]
    labels = [(date.isoformat(), WEEKDAYS_FA[date.weekday()]) for date in dates]
    return {days: day_series(amounts, traffic, days, labels) for days in CHART_RANGES}


async def top_users(pg: Any, admin_username: str) -> list[TopUser] | None:
    """The admin's users who used the most in their current period; ``None`` when the panel does not answer."""
    name = str(admin_username or "").strip()
    if not name:
        return []
    try:
        page = await pg.get_users(admin=name, limit=TOP_USERS, offset=0, sort="-used_traffic", cache_max_age=TOP_CACHE_SECONDS)
    except (PasarGuardError, httpx.HTTPError, TimeoutError):
        logger.warning("top users of a representative could not be read", exc_info=True)
        return None
    rows = page.get("users") if isinstance(page, dict) else None
    if not isinstance(rows, list):
        return None
    found = [TopUser(str(row.get("username") or ""), int(row.get("used_traffic") or 0)) for row in rows if isinstance(row, dict)]
    return [one for one in found if one.username and one.used > 0]


async def usage_report(session: AsyncSession, profile: ResellerProfile, pg: Any, *, now: datetime | None = None) -> UsageReport:
    """The whole report of one PAYG shop; the caller checked who may read it."""
    moment = now or datetime.now(timezone.utc)
    this_hour = moment.astimezone(TEHRAN).replace(minute=0, second=0, microsecond=0, tzinfo=None)
    shop_id = int(profile.user_id)
    spent = await _spent_by_hour(session, shop_id, moment - timedelta(days=DAYS_READ))
    charts = {HOURS_SHOWN: _hour_series(spent, this_hour), **_day_series_of(spent, this_hour)}
    balance, bills_usage = await payg_available_balance(session, profile), await shop_bills_usage(session, profile)
    runway = await runway_of(session, shop_id, balance, now=moment) if bills_usage else None
    cap = await cap_view(session, profile)
    admin_username = str(profile.pg_admin_username or "")
    # The panel may be slow: nothing in the database waits for it.
    await session.commit()
    busiest, counter = await asyncio.gather(top_users(pg, admin_username), panel_counter(pg, admin_username))
    return UsageReport(
        charts=charts, totals={days: Spent(one["total"], sum(day["extra"] for day in one["days"])) for days, one in charts.items()},
        balance=balance, bills_usage=bills_usage, time_left=runway.text if runway is not None else None,
        top_users=busiest, cap=cap, unbilled=await unbilled_usage(session, profile, counter),
    )


def mini_usage(report: UsageReport) -> dict[str, Any]:
    """The report as the Mini App shows it."""
    def item(label: str, amount: int, traffic: int) -> dict[str, Any]:
        return {"label": label, "amount": amount, "traffic": to_fa_digits(format_bytes(traffic))}

    return {
        "balance": report.balance, "time_left": report.time_left, "bills_usage": report.bills_usage,
        "unbilled": None if report.unbilled is None else {
            "text": report.unbilled.text, "start": report.unbilled.start, "end": report.unbilled.end,
        },
        "cap": None if report.cap is None else {
            "gb": report.cap.gb, "text": report.cap.text, "is_cut": report.cap.is_cut, "choices": list(SUGGESTED_GB),
        },
        "totals": [item(name, report.totals[key].amount, report.totals[key].traffic) for key, name in RANGE_NAMES.items()],
        "hours": [item(one.label, one.amount, one.traffic) for one in report.hours],
        "top_users": None if report.top_users is None else [
            {"username": one.username, "used": to_fa_digits(format_bytes(one.used))} for one in report.top_users
        ],
    }
