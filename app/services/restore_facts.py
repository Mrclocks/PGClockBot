"""What the live database knows that an older backup does not, read right before a restore replaces it.

Restoring yesterday's backup takes representatives back to a period that has meanwhile been renewed,
and opens work the panel already did (a delivered reservation, a resumed service). These few facts are
kept through the restore, so ``restore_carry`` can put them on the restored rows. Money is never part
of them: wallets are exactly what the backup holds.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import Connection, create_engine, func, select

from app.db.engine_url import to_sync_url
from app.db.models import (
    BroadcastLog,
    Order,
    OrderStatus,
    PgAdminSubscription,
    ResellerProfile,
    RewardGrant,
    ServiceEmergency,
    ServiceFreeze,
    ServiceHold,
    ServiceReservation,
    UserService,
)

logger = logging.getLogger(__name__)

FACTS_VERSION = 1
CONNECT_TIMEOUT_SECONDS = 15
# An order that was open in a backup is finished within days; older ones cannot be what a restore reopens.
ORDERS_LOOKBACK = timedelta(days=120)
PERIOD_FIELDS = (
    "plan_id", "access_status", "started_at", "expires_at", "base_gb", "base_users", "extra_gb_purchased",
    "extra_users_purchased", "carried_gb", "prepaid_gb", "expired_at", "expiry_disabled_user_ids", "access_pending",
    "refill_pending", "refill_from_bytes",
    "last_renewed_at", "renew_generation", "period_price", "period_paid", "warn_sent_at", "updated_at",
)


@dataclass(frozen=True, slots=True)
class FinishedWork:
    """A table whose rows act on the panel by themselves, and the states that mean the panel has it."""

    model: Any
    states: tuple[str, ...]


# Only states that gave the customer something, or sent it. A refused or refunded row is left out on purpose:
# its money went back into a wallet the backup does not know, so the restored row must run its course again.
FINISHED_WORK: dict[str, FinishedWork] = {
    "orders": FinishedWork(Order, (OrderStatus.DELIVERED.value,)),
    "service_reservations": FinishedWork(ServiceReservation, ("done",)),
    "service_freezes": FinishedWork(ServiceFreeze, ("done", "closed")),
    "service_holds": FinishedWork(ServiceHold, ("released", "closed")),
    "service_emergencies": FinishedWork(ServiceEmergency, ("applied",)),
    "reward_grants": FinishedWork(RewardGrant, ("applied",)),
    "broadcast_logs": FinishedWork(BroadcastLog, ("done", "cancelled", "failed")),
}


def encoded(value: Any) -> Any:
    return value.astimezone(timezone.utc).isoformat() if isinstance(value, datetime) else value


def created_key(created_at: datetime | None) -> int:
    """The creation time that proves a restored row is the same row, not another one with its id."""
    return int(created_at.timestamp()) if created_at is not None else 0


def _periods(conn: Connection) -> dict[str, dict[str, Any]]:
    columns = [getattr(PgAdminSubscription, name) for name in PERIOD_FIELDS]
    rows = conn.execute(select(PgAdminSubscription.pg_username, PgAdminSubscription.created_at, *columns))
    return {
        row[0]: {"created": created_key(row[1]), **{name: encoded(v) for name, v in zip(PERIOD_FIELDS, row[2:], strict=True)}}
        for row in rows
    }


def _finished(conn: Connection, now: datetime) -> dict[str, dict[str, list[list[int]]]]:
    found: dict[str, dict[str, list[list[int]]]] = {}
    for table, work in FINISHED_WORK.items():
        query = select(work.model.id, work.model.status, work.model.created_at).where(work.model.status.in_(work.states))
        if work.model is Order:
            query = query.where(Order.created_at >= now - ORDERS_LOOKBACK)
        by_state: dict[str, list[list[int]]] = {}
        for row_id, state, created in conn.execute(query):
            by_state.setdefault(state, []).append([int(row_id), created_key(created)])
        found[table] = by_state
    return found


def _names(rows: Iterable[Any]) -> list[str]:
    return sorted({str(name).strip() for (name,) in rows if name and str(name).strip()})


def read_facts(conn: Connection, *, now: datetime) -> dict[str, Any]:
    return {
        "version": FACTS_VERSION,
        "taken_at": now.isoformat(),
        "periods": _periods(conn),
        "finished": _finished(conn, now),
        "representatives": _names(conn.execute(select(ResellerProfile.pg_admin_username))),
        "newest_service": created_key(conn.execute(select(func.max(UserService.created_at))).scalar()),
    }


def capture_facts(database_url: str) -> dict[str, Any] | None:
    """The facts of the live database; None when it cannot be read (then the review asks more questions)."""
    url = to_sync_url(database_url)
    engine = create_engine(url, connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS})
    try:
        with engine.connect() as conn:
            return read_facts(conn, now=datetime.now(timezone.utc))
    except Exception:  # noqa: BLE001 - a broken live database is a reason to restore, never a reason not to
        logger.warning("the live database could not be read before the restore", exc_info=True)
        return None
    finally:
        engine.dispose()
