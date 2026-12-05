"""What a plan category sells besides its fixed plans: a custom plan and wholesale terms.

A category's ``PlanCategorySales`` row only stores what the category changes; every empty value
falls back to the shop's own custom-plan or wholesale setting. Callers receive the shop settings
with the category's values laid over them, so the existing bound, price and tier helpers read
them unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PlanCategory, PlanCategorySales, ResellerSetting
from app.services.plan_categories import AUDIENCE_USERS, category_matches_shop, normalize_audience

CUSTOM_PLAN_UNCONFIGURED = "پلن دلخواه فعلاً در دسترس نیست؛ لطفاً یکی از پلن‌های آماده را انتخاب کنید"
CUSTOM_UNAVAILABLE_IN_CATEGORY = "پلن دلخواه در این دسته در دسترس نیست"

# Shop setting key -> PlanCategorySales column that may replace it.
CUSTOM_VALUE_COLUMNS: dict[str, str] = {
    "custom_plan_price_per_gb": "custom_price_per_gb",
    "custom_plan_price_per_day": "custom_price_per_day",
    "custom_plan_min_gb": "custom_min_gb",
    "custom_plan_max_gb": "custom_max_gb",
    "custom_plan_min_days": "custom_min_days",
    "custom_plan_max_days": "custom_max_days",
}
WHOLESALE_VALUE_COLUMNS: dict[str, str] = {
    "wholesale_min_qty": "wholesale_min_qty",
    "wholesale_max_qty": "wholesale_max_qty",
    "wholesale_tiers": "wholesale_tiers",
}
_LINK_KEYS = ("custom_plan_template_id", "custom_plan_group_ids")
# Where a category shows its «پلن دلخواه» button: above or below its plans.
CUSTOM_POSITION_TOP = "top"
CUSTOM_POSITION_BOTTOM = "bottom"
CUSTOM_POSITIONS: dict[str, str] = {
    CUSTOM_POSITION_TOP: "بالای پلن‌ها",
    CUSTOM_POSITION_BOTTOM: "زیر پلن‌ها",
}


@dataclass(frozen=True, slots=True)
class CustomScope:
    """The custom-plan terms of one purchase: the whole shop's, or one category's."""

    ui: dict
    category_id: int | None = None
    # True when the category names its own PasarGuard template or groups.
    has_own_link: bool = False
    position: str = CUSTOM_POSITION_BOTTOM


@dataclass(frozen=True, slots=True)
class CustomLink:
    template_id: int | None
    group_ids: str | None

    @property
    def is_set(self) -> bool:
        return bool(self.template_id or self.group_ids)


@dataclass(frozen=True, slots=True)
class CustomTerms:
    """Volume and day limits of a custom plan and its prices (per GB, per day)."""

    min_gb: int
    max_gb: int
    min_days: int
    max_days: int
    price_per_gb: int
    price_per_day: int


def _setting_int(ui: dict, key: str, default: int) -> int:
    try:
        return int(float(ui.get(key) or default))
    except (TypeError, ValueError, OverflowError):
        return default


def custom_terms(ui: dict) -> CustomTerms:
    """The custom-plan terms in ``ui``; a maximum is never below its minimum, nothing below one."""
    min_gb = max(1, _setting_int(ui, "custom_plan_min_gb", 1))
    min_days = max(1, _setting_int(ui, "custom_plan_min_days", 1))
    return CustomTerms(
        min_gb=min_gb,
        max_gb=max(min_gb, _setting_int(ui, "custom_plan_max_gb", 500)),
        min_days=min_days,
        max_days=max(min_days, _setting_int(ui, "custom_plan_max_days", 365)),
        price_per_gb=max(0, _setting_int(ui, "custom_plan_price_per_gb", 1000)),
        price_per_day=max(0, _setting_int(ui, "custom_plan_price_per_day", 500)),
    )


def _overlay(ui: dict, row: PlanCategorySales | None, columns: dict[str, str]) -> dict:
    merged = dict(ui)
    if row is None:
        return merged
    for key, column in columns.items():
        value = getattr(row, column)
        if value is not None and str(value).strip() != "":
            merged[key] = str(value)
    return merged


async def sales_row(session: AsyncSession, category_id: int) -> PlanCategorySales | None:
    return await session.get(PlanCategorySales, int(category_id))


def is_users_category_of_shop(category: PlanCategory | None, shop_id: int | None) -> bool:
    """An active users category of ``shop_id`` (the platform's when None)."""
    return category_matches_shop(category, shop_id) and normalize_audience(category.audience) == AUDIENCE_USERS


async def category_custom_scope(
    session: AsyncSession, ui: dict, *, category_id: int, shop_id: int | None
) -> CustomScope:
    """The custom-plan terms inside ``category_id``; ValueError when the category does not sell one.

    The category is checked against the shop on every call, so an id carried in a button or
    in conversation state never reaches another shop's category.
    """
    category = await session.get(PlanCategory, int(category_id))
    row = await sales_row(session, category_id) if is_users_category_of_shop(category, shop_id) else None
    if row is None or not row.custom_enabled:
        raise ValueError(CUSTOM_UNAVAILABLE_IN_CATEGORY)
    merged = _overlay(ui, row, CUSTOM_VALUE_COLUMNS)
    has_own_link = bool(row.custom_template_id or (row.custom_group_ids or "").strip())
    if has_own_link:
        merged["custom_plan_template_id"] = str(row.custom_template_id or "")
        merged["custom_plan_group_ids"] = "" if row.custom_template_id else (row.custom_group_ids or "").strip()
    position = row.custom_position if row.custom_position in CUSTOM_POSITIONS else CUSTOM_POSITION_BOTTOM
    return CustomScope(ui=merged, category_id=int(category_id), has_own_link=has_own_link, position=position)


async def custom_scope(
    session: AsyncSession, ui: dict, *, category_id: int | None, shop_id: int | None
) -> CustomScope:
    """The shop's custom plan (``category_id`` None) or one category's."""
    if category_id is None:
        return CustomScope(ui=dict(ui))
    return await category_custom_scope(session, ui, category_id=category_id, shop_id=shop_id)


async def custom_link(session: AsyncSession, scope: CustomScope, *, shop_id: int | None) -> CustomLink:
    """The PasarGuard template or groups a custom service is created with.

    A shop never inherits the platform's link: without the category's own, it uses only the
    values the shop saved itself.
    """
    values = scope.ui
    if shop_id and not scope.has_own_link:
        own = await session.scalars(
            select(ResellerSetting).where(
                ResellerSetting.reseller_user_id == int(shop_id),
                ResellerSetting.key.in_(_LINK_KEYS),
            )
        )
        values = {row.key: row.value for row in own.all()}
    template_raw = str(values.get("custom_plan_template_id") or "").strip()
    template_id = int(template_raw) if template_raw.isdigit() else None
    group_ids = None if template_id else (str(values.get("custom_plan_group_ids") or "").strip() or None)
    return CustomLink(template_id=template_id, group_ids=group_ids)


async def custom_category_ids(session: AsyncSession, ui: dict, *, shop_id: int | None) -> set[int]:
    """Active users categories of the shop whose custom plan is on sale.

    A category sells it when switched on and linked to PasarGuard: by its own template or
    groups, or else by the shop's custom-plan link. Two queries, whatever the category count.
    """
    owner = PlanCategory.owner_reseller_id.is_(None) if not shop_id else PlanCategory.owner_reseller_id == int(shop_id)
    rows = (
        await session.scalars(
            select(PlanCategorySales)
            .join(PlanCategory, PlanCategorySales.category_id == PlanCategory.id)
            .where(
                owner,
                PlanCategory.is_active.is_(True),
                PlanCategory.audience == AUDIENCE_USERS,
                PlanCategorySales.custom_enabled.is_(True),
            )
        )
    ).all()
    if not rows:
        return set()
    shop_linked = (await custom_link(session, CustomScope(ui=dict(ui)), shop_id=shop_id)).is_set
    return {
        int(row.category_id)
        for row in rows
        if shop_linked or row.custom_template_id or (row.custom_group_ids or "").strip()
    }


async def category_wholesale_ui(session: AsyncSession, ui: dict, *, category_id: int | None) -> dict:
    """The shop settings with the wholesale terms of ``category_id`` laid over them."""
    if category_id is None:
        return dict(ui)
    return _overlay(ui, await sales_row(session, category_id), WHOLESALE_VALUE_COLUMNS)
