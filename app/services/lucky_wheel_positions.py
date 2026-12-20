"""Where each prize sits on the lucky wheel: positions 1..N instead of free sort numbers.

The panel offers each prize a position from 1 to the number of prizes; picking a position another
prize holds swaps the two, so no two prizes ever share one. Positions are stored in the existing
``sort_order`` column, renumbered 1..N on every move, so the wheel, the bot and the Mini App keep
reading the same order. Removed (archived) prizes hold no position.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LuckyWheelPrize
from app.services.numbers import normalize_number_text, to_fa_digits


@dataclass(slots=True, frozen=True)
class PositionOption:
    """One entry of the position menu: the number and who holds it now."""

    value: int
    label: str


def _ordered(prizes: Iterable[Any]) -> list[Any]:
    """Prizes that hold a position, in wheel order; ties (old data) fall back to creation order."""
    live = [p for p in prizes if not getattr(p, "archived", False)]
    return sorted(live, key=lambda p: (int(p.sort_order or 0), int(p.id)))


def wheel_positions(prizes: Iterable[Any]) -> dict[int, int]:
    """Each live prize's position on the wheel, from 1."""
    return {int(p.id): index for index, p in enumerate(_ordered(prizes), start=1)}


def position_options(prizes: Iterable[Any], *, for_new: bool) -> list[PositionOption]:
    """The menu of positions: 1..N for an existing prize, 1..N+1 (the last one free) for a new one."""
    options = [
        PositionOption(index, f"{to_fa_digits(index)} — الان «{p.label}»")
        for index, p in enumerate(_ordered(prizes), start=1)
    ]
    if for_new:
        options.append(PositionOption(len(options) + 1, f"{to_fa_digits(len(options) + 1)} — آخر چرخ"))
    return options


def end_sort_order(prizes: Iterable[Any]) -> int:
    """A sort number after every live prize, so a new prize starts at the end of the wheel."""
    return max((int(p.sort_order or 0) for p in _ordered(prizes)), default=0) + 1


def parse_position(raw: Any, *, count: int) -> int | None:
    """A position from form text (Persian digits too) in ``[1, count]``; None when left empty."""
    text = normalize_number_text(str(raw if raw is not None else "")).strip()
    if not text:
        return None
    if not text.isdigit() or not 1 <= int(text) <= max(1, count):
        raise ValueError(f"«جایگاه روی چرخ» باید عددی از ۱ تا {to_fa_digits(max(1, count))} باشد.")
    return int(text)


def swapped_order(prize_ids: Sequence[int], prize_id: int, position: int) -> list[int]:
    """``prize_ids`` with ``prize_id`` moved to ``position`` by swapping with the prize there."""
    order = list(prize_ids)
    current = order.index(prize_id)
    target = min(max(position, 1), len(order)) - 1
    order[current], order[target] = order[target], order[current]
    return order


def _scope_clause(reseller_id: int | None):
    if reseller_id is None:
        return LuckyWheelPrize.reseller_id.is_(None)
    return LuckyWheelPrize.reseller_id == int(reseller_id)


async def live_prizes_for_update(session: AsyncSession, *, reseller_id: int | None) -> list[LuckyWheelPrize]:
    """The shop's live prizes in wheel order, locked so two editors cannot interleave a renumbering."""
    rows = await session.scalars(
        select(LuckyWheelPrize)
        .where(_scope_clause(reseller_id), LuckyWheelPrize.archived.isnot(True))
        .order_by(LuckyWheelPrize.sort_order.asc(), LuckyWheelPrize.id.asc())
        .with_for_update()
    )
    return list(rows.all())


async def place_prize(
    session: AsyncSession, *, reseller_id: int | None, prize_id: int, position: int | None
) -> None:
    """Put the shop's prize at ``position`` (swapping with its holder) and renumber all to 1..N.

    ``None`` keeps the prize where it is and only renumbers. The caller commits.
    """
    prizes = await live_prizes_for_update(session, reseller_id=reseller_id)
    ids = [int(p.id) for p in prizes]
    if int(prize_id) not in ids:
        raise ValueError("جایزه پیدا نشد")
    order = swapped_order(ids, int(prize_id), position) if position is not None else ids
    by_id = {int(p.id): p for p in prizes}
    for index, pid in enumerate(order, start=1):
        if int(by_id[pid].sort_order or 0) != index:
            by_id[pid].sort_order = index
    await session.flush()
