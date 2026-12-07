"""Staff edits of a category's own wholesale terms.

Values are validated here, not in the route: an empty field keeps the shop's own setting, a
number outside its range is refused with a message the panel shows as is. A category's custom
plan is edited through ``custom_plan_places``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PlanCategory, PlanCategorySales
from app.services.category_sales import sales_row
from app.services.numbers import parse_optional_int
from app.services.orders import parse_wholesale_tiers

MAX_TIER_ROWS = 5
MAX_QTY = 10_000

_WHOLESALE_NUMBERS: dict[str, tuple[str, str, int, int]] = {
    "wholesale_min_qty": ("wholesale_min_qty", "حداقل تعداد", 1, MAX_QTY),
    "wholesale_max_qty": ("wholesale_max_qty", "حداکثر تعداد", 1, MAX_QTY),
}


@dataclass(slots=True)
class CategoryWholesaleInput:
    """A validated category wholesale form; ``None`` values keep the shop's own setting."""

    min_qty: int | None = None
    max_qty: int | None = None
    # JSON tiers, or None for the shop's tiers.
    tiers: str | None = None


def _is_on(raw: object) -> bool:
    return str(raw or "").strip().lower() in {"1", "on", "true", "yes"}


def _bounded_int(raw: object, *, label: str, minimum: int, maximum: int) -> int | None:
    try:
        value = parse_optional_int(str(raw or ""))
    except (ValueError, OverflowError):
        raise ValueError(f"{label}: عدد معتبر وارد کنید") from None
    if value is not None and not minimum <= value <= maximum:
        raise ValueError(f"{label} باید بین {minimum} تا {maximum} باشد")
    return value


def _tiers(form: Mapping[str, object]) -> str | None:
    """The category's own discount tiers, or None to keep the shop's."""
    if not _is_on(form.get("wholesale_own_tiers")):
        return None
    rows = []
    for index in range(1, MAX_TIER_ROWS + 1):
        minimum = _bounded_int(form.get(f"tier_min_{index}"), label="تعداد پله", minimum=1, maximum=MAX_QTY)
        percent = _bounded_int(form.get(f"tier_pct_{index}"), label="درصد تخفیف", minimum=0, maximum=100)
        if minimum is None and percent is None:
            continue
        if minimum is None or percent is None:
            raise ValueError("برای هر پلهٔ تخفیف، هم تعداد و هم درصد را وارد کنید")
        rows.append({"min": minimum, "percent": percent})
    return json.dumps(parse_wholesale_tiers(json.dumps(rows)), ensure_ascii=False)


def parse_category_wholesale_form(form: Mapping[str, object]) -> CategoryWholesaleInput:
    """Validate the category wholesale form; ValueError with a message the panel can show."""
    numbers = {
        column: _bounded_int(form.get(name), label=label, minimum=low, maximum=high)
        for name, (column, label, low, high) in _WHOLESALE_NUMBERS.items()
    }
    low, high = numbers["wholesale_min_qty"], numbers["wholesale_max_qty"]
    if low is not None and high is not None and high < low:
        raise ValueError("حداکثر تعداد نمی‌تواند کمتر از حداقل تعداد باشد")
    return CategoryWholesaleInput(min_qty=low, max_qty=high, tiers=_tiers(form))


async def save_category_wholesale(
    session: AsyncSession, category: PlanCategory, data: CategoryWholesaleInput
) -> None:
    """Store the category's wholesale terms; the caller checked the category is the staff's own."""
    row = await sales_row(session, category.id)
    if row is None:
        row = PlanCategorySales(category_id=int(category.id))
        session.add(row)
    row.wholesale_min_qty = data.min_qty
    row.wholesale_max_qty = data.max_qty
    row.wholesale_tiers = data.tiers
    await session.commit()


def tier_rows(raw: str | None) -> list[dict]:
    """``MAX_TIER_ROWS`` rows for the form: the saved tiers, then empty ones."""
    rows = parse_wholesale_tiers(raw)[:MAX_TIER_ROWS]
    return rows + [{}] * (MAX_TIER_ROWS - len(rows))


async def category_sales_rows(
    session: AsyncSession, categories: list[PlanCategory]
) -> dict[int, PlanCategorySales]:
    """The saved terms of ``categories`` (already the staff's own), keyed by category id, in one query."""
    ids = [int(c.id) for c in categories]
    if not ids:
        return {}
    rows = await session.scalars(select(PlanCategorySales).where(PlanCategorySales.category_id.in_(ids)))
    return {int(row.category_id): row for row in rows.all()}
