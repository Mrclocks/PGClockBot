"""Tokens used per shop and month, and the limit that stops new requests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AssistantUsage
from app.services.assistant_settings import UNLIMITED
from app.services.jalali_date import format_jalali

WARN_PERCENT = 80
FULL_PERCENT = 100


@dataclass(frozen=True, slots=True)
class MonthUsage:
    tokens: int
    requests: int
    limit: int

    @property
    def percent(self) -> int:
        if self.limit == UNLIMITED:
            return 0
        return min(FULL_PERCENT, self.tokens * 100 // self.limit)

    @property
    def is_full(self) -> bool:
        return self.limit != UNLIMITED and self.tokens >= self.limit

    @property
    def is_near_full(self) -> bool:
        return not self.is_full and self.percent >= WARN_PERCENT


def current_month(now: datetime | None = None) -> str:
    """The Jalali month in Tehran, ``1405-10``: the month the owner sees on the calendar."""
    year, month, _day = format_jalali(now or datetime.now(timezone.utc)).split("/")
    return f"{year}-{month}"


async def load_usage(session: AsyncSession, *, shop_id: int | None, limit: int) -> MonthUsage:
    row = (await session.execute(
        select(AssistantUsage.tokens, AssistantUsage.requests).where(
            AssistantUsage.shop_key == int(shop_id or 0), AssistantUsage.month == current_month()
        )
    )).first()
    tokens, requests = (int(row[0]), int(row[1])) if row else (0, 0)
    return MonthUsage(tokens, requests, limit)


async def add_usage(session: AsyncSession, *, shop_id: int | None, tokens: int, requests: int) -> None:
    """Add to this month's counters in one statement, so parallel answers are all counted."""
    statement = insert(AssistantUsage).values(
        shop_key=int(shop_id or 0), month=current_month(), tokens=tokens, requests=requests
    )
    await session.execute(statement.on_conflict_do_update(
        index_elements=[AssistantUsage.shop_key, AssistantUsage.month],
        set_={
            "tokens": AssistantUsage.tokens + statement.excluded.tokens,
            "requests": AssistantUsage.requests + statement.excluded.requests,
        },
    ))
    await session.commit()
