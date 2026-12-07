"""Staff edits of a category's custom plan and wholesale terms, and adopting older custom services.

Values are validated here, not in the route: an empty field keeps the shop's own setting, a
number outside its range is refused with a message the panel shows as is.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, Plan, PlanCategory, PlanCategorySales, UserService
from app.services.category_sales import (
    CUSTOM_POSITION_BOTTOM,
    CUSTOM_POSITION_TOP,
    CUSTOM_POSITIONS,
    sales_row,
)
from app.services.plan_categories import AUDIENCE_USERS, normalize_audience
from app.services.custom_plans import CUSTOM_ORDER_NOTE
from app.services.numbers import parse_optional_int
from app.services.orders import parse_wholesale_tiers

LINK_INHERIT = "inherit"
LINK_GROUPS = "groups"
LINK_TEMPLATE = "template"
LINK_MODES = (LINK_INHERIT, LINK_GROUPS, LINK_TEMPLATE)
MAX_TIER_ROWS = 5
# Which part of the category's terms a form carries: the panel page sends all of them, the
# «دلخواه» pane of the plan modal only the custom plan's (its wholesale terms stay as they are).
PART_ALL = "all"
PART_CUSTOM = "custom"
STATUS_OFF = "خاموش"
STATUS_ON = {CUSTOM_POSITION_TOP: "روشن · بالا", CUSTOM_POSITION_BOTTOM: "روشن · زیر"}
MAX_PRICE = 1_000_000_000
MAX_GB = 100_000
MAX_DAYS = 3650
MAX_QTY = 10_000

# Form field -> (column, label, minimum, maximum)
_CUSTOM_NUMBERS: dict[str, tuple[str, str, int, int]] = {
    "custom_price_per_gb": ("custom_price_per_gb", "قیمت هر گیگ", 0, MAX_PRICE),
    "custom_price_per_day": ("custom_price_per_day", "قیمت هر روز", 0, MAX_PRICE),
    "custom_min_gb": ("custom_min_gb", "حداقل حجم", 1, MAX_GB),
    "custom_max_gb": ("custom_max_gb", "حداکثر حجم", 1, MAX_GB),
    "custom_min_days": ("custom_min_days", "حداقل مدت", 1, MAX_DAYS),
    "custom_max_days": ("custom_max_days", "حداکثر مدت", 1, MAX_DAYS),
}
_WHOLESALE_NUMBERS: dict[str, tuple[str, str, int, int]] = {
    "wholesale_min_qty": ("wholesale_min_qty", "حداقل تعداد", 1, MAX_QTY),
    "wholesale_max_qty": ("wholesale_max_qty", "حداکثر تعداد", 1, MAX_QTY),
}


@dataclass(slots=True)
class CategorySalesInput:
    """A validated category sales form; ``None`` values keep the shop's own setting."""

    custom_enabled: bool = False
    custom_position: str = CUSTOM_POSITION_BOTTOM
    numbers: dict[str, int | None] = field(default_factory=dict)
    link_mode: str = LINK_INHERIT
    template_id: int | None = None
    group_ids: list[int] = field(default_factory=list)
    # JSON tiers, or None for the shop's tiers.
    wholesale_tiers: str | None = None
    part: str = PART_ALL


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


def _numbers(form: Mapping[str, object], spec: dict[str, tuple[str, str, int, int]]) -> dict[str, int | None]:
    return {
        column: _bounded_int(form.get(name), label=label, minimum=low, maximum=high)
        for name, (column, label, low, high) in spec.items()
    }


def _check_pair(values: dict[str, int | None], low: str, high: str, message: str) -> None:
    if values.get(low) is not None and values.get(high) is not None and values[high] < values[low]:
        raise ValueError(message)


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


def parse_category_sales_form(form: Mapping[str, object], *, group_ids: list[int]) -> CategorySalesInput:
    """Validate the category sales form; ValueError with a message the panel can show."""
    part = PART_CUSTOM if str(form.get("part") or "") == PART_CUSTOM else PART_ALL
    numbers = _numbers(form, _CUSTOM_NUMBERS)
    if part == PART_ALL:
        numbers.update(_numbers(form, _WHOLESALE_NUMBERS))
    _check_pair(numbers, "custom_min_gb", "custom_max_gb", "حداکثر حجم نمی‌تواند کمتر از حداقل حجم باشد")
    _check_pair(numbers, "custom_min_days", "custom_max_days", "حداکثر مدت نمی‌تواند کمتر از حداقل مدت باشد")
    _check_pair(numbers, "wholesale_min_qty", "wholesale_max_qty", "حداکثر تعداد نمی‌تواند کمتر از حداقل تعداد باشد")
    position = str(form.get("custom_position") or CUSTOM_POSITION_BOTTOM)
    if position not in CUSTOM_POSITIONS:
        raise ValueError("جای دکمهٔ پلن دلخواه نامعتبر است")
    link_mode = str(form.get("link_mode") or LINK_INHERIT)
    if link_mode not in LINK_MODES:
        raise ValueError("روش اتصال پاسارگارد نامعتبر است")
    template_id = None
    if link_mode == LINK_TEMPLATE:
        template_id = _bounded_int(form.get("custom_template_id"), label="تمپلیت", minimum=1, maximum=2**31 - 1)
        if template_id is None:
            raise ValueError("تمپلیت پاسارگارد را انتخاب کنید")
    if link_mode == LINK_GROUPS and not group_ids:
        raise ValueError("حداقل یک گروه پاسارگارد انتخاب کنید")
    return CategorySalesInput(
        custom_enabled=_is_on(form.get("custom_enabled")),
        custom_position=position,
        numbers=numbers,
        link_mode=link_mode,
        template_id=template_id,
        group_ids=sorted(set(group_ids)) if link_mode == LINK_GROUPS else [],
        wholesale_tiers=_tiers(form) if part == PART_ALL else None,
        part=part,
    )


async def save_category_sales(session: AsyncSession, category: PlanCategory, data: CategorySalesInput) -> None:
    """Store the category's terms; the caller has checked the category belongs to the staff's shop."""
    row = await sales_row(session, category.id)
    if row is None:
        row = PlanCategorySales(category_id=int(category.id))
        session.add(row)
    row.custom_enabled = data.custom_enabled
    row.custom_position = data.custom_position
    for column, value in data.numbers.items():
        setattr(row, column, value)
    row.custom_template_id = data.template_id
    row.custom_group_ids = ",".join(str(gid) for gid in data.group_ids) or None
    if data.part == PART_ALL:
        row.wholesale_tiers = data.wholesale_tiers
    await session.commit()


@dataclass(frozen=True, slots=True)
class CategoryCustomView:
    """One users category as the «دلخواه» pane offers it: its terms and a short status."""

    category: PlanCategory
    row: PlanCategorySales | None
    status: str


def _custom_status(row: PlanCategorySales | None) -> str:
    if row is None or not row.custom_enabled:
        return STATUS_OFF
    return STATUS_ON.get(row.custom_position, STATUS_ON[CUSTOM_POSITION_BOTTOM])


async def category_custom_views(session: AsyncSession, categories: list[PlanCategory]) -> list[CategoryCustomView]:
    """The active users categories among ``categories`` (already the staff's own), with one query for their terms."""
    offered = [
        c for c in categories
        if c.is_active and normalize_audience(c.audience) == AUDIENCE_USERS
    ]
    if not offered:
        return []
    rows = await session.scalars(
        select(PlanCategorySales).where(PlanCategorySales.category_id.in_([int(c.id) for c in offered]))
    )
    by_id = {int(row.category_id): row for row in rows.all()}
    return [CategoryCustomView(c, by_id.get(int(c.id)), _custom_status(by_id.get(int(c.id)))) for c in offered]


def _legacy_custom_plans(owner_id: int | None):
    """Per-order custom plans of the shop that no category holds and a service still uses."""
    owner = Plan.owner_reseller_id.is_(None) if owner_id is None else Plan.owner_reseller_id == int(owner_id)
    custom_plan_ids = select(Order.plan_id).where(Order.note == CUSTOM_ORDER_NOTE, Order.plan_id.is_not(None))
    used_plan_ids = select(UserService.plan_id).where(UserService.plan_id.is_not(None))
    return (
        owner,
        Plan.category_id.is_(None),
        Plan.is_active.is_(False),
        Plan.id.in_(custom_plan_ids),
        Plan.id.in_(used_plan_ids),
    )


async def legacy_custom_service_count(session: AsyncSession, *, owner_id: int | None) -> int:
    """Services of the shop bought with a custom plan before it could belong to a category."""
    plan_ids = select(Plan.id).where(*_legacy_custom_plans(owner_id))
    count = await session.scalar(select(func.count()).select_from(UserService).where(UserService.plan_id.in_(plan_ids)))
    return int(count or 0)


async def adopt_legacy_custom_services(session: AsyncSession, category: PlanCategory) -> int:
    """Put the shop's older custom-plan services in ``category``; returns how many plans moved.

    Only the per-order plans of the category's own shop change, so another shop's services stay
    as they are. From then on those services renew and buy packs within the category.
    """
    result = await session.execute(
        update(Plan)
        .where(*_legacy_custom_plans(category.owner_reseller_id))
        .values(category_id=int(category.id))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return int(result.rowcount or 0)
