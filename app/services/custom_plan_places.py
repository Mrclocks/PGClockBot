"""Where a shop's custom plan (پلن دلخواه) lives, and staff edits of it.

A custom plan lives in one place: the shop's main menu (stored in the shop's ``custom_plan_*``
settings) or one users category (its ``PlanCategorySales`` row). A shop has at most one per place.
Saving a plan into another place moves it: the old place stops selling it and the services already
sold with it follow, so their renewals and packs come from the new place.

Saved values are always explicit; a category row with empty values left over from older versions
is read through the shop's values (``category_sales``) and becomes explicit on its next save.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, Plan, PlanCategory, PlanCategorySales
from app.services.category_sales import (
    CUSTOM_POSITION_BOTTOM,
    CUSTOM_POSITIONS,
    CustomLink,
    CustomScope,
    CustomTerms,
    custom_link,
    custom_terms,
    is_users_category_of_shop,
)
from app.services.custom_plans import CUSTOM_ORDER_NOTE
from app.services.numbers import parse_optional_int
from app.services.plan_categories import AUDIENCE_USERS, normalize_audience
from app.services.users import on, set_settings_bulk

# The place key of the shop's main menu; a category's place key is its id.
SHOP_PLACE = "shop"
MAX_PRICE = 1_000_000_000
MAX_GB = 100_000
MAX_DAYS = 3650
PLACE_TAKEN = "این جا از قبل پلن دلخواه دارد؛ همان را از فهرست پلن‌ها ویرایش کنید"
PLACE_NOT_FOUND = "دستهٔ انتخاب‌شده پیدا نشد یا خاموش است"
NOT_FOUND = "پلن دلخواه پیدا نشد"
TEMPLATE_REQUIRED = "تمپلیت پاسارگارد را انتخاب کنید"
GROUPS_REQUIRED = "حداقل یک گروه پاسارگارد انتخاب کنید"

# Form field -> (CustomTerms field, label, minimum, maximum). The names are the shop settings' own.
_NUMBERS: dict[str, tuple[str, str, int, int]] = {
    "custom_plan_price_per_gb": ("price_per_gb", "قیمت هر گیگ", 0, MAX_PRICE),
    "custom_plan_price_per_day": ("price_per_day", "قیمت هر روز", 0, MAX_PRICE),
    "custom_plan_min_gb": ("min_gb", "حداقل حجم", 1, MAX_GB),
    "custom_plan_max_gb": ("max_gb", "حداکثر حجم", 1, MAX_GB),
    "custom_plan_min_days": ("min_days", "حداقل مدت", 1, MAX_DAYS),
    "custom_plan_max_days": ("max_days", "حداکثر مدت", 1, MAX_DAYS),
}
# CustomTerms field -> PlanCategorySales column.
_ROW_COLUMNS: dict[str, str] = {
    "price_per_gb": "custom_price_per_gb",
    "price_per_day": "custom_price_per_day",
    "min_gb": "custom_min_gb",
    "max_gb": "custom_max_gb",
    "min_days": "custom_min_days",
    "max_days": "custom_max_days",
}
# CustomTerms field -> shop setting.
_SETTING_OF = {attr: name for name, (attr, *_rest) in _NUMBERS.items()}


@dataclass(frozen=True, slots=True)
class CustomPlanView:
    """One place's custom plan as the panel shows and edits it, with the values a sale uses."""

    category: PlanCategory | None
    enabled: bool
    position: str
    terms: CustomTerms
    link: CustomLink

    @property
    def place(self) -> str:
        return SHOP_PLACE if self.category is None else str(int(self.category.id))

    @property
    def category_id(self) -> int | None:
        return None if self.category is None else int(self.category.id)


@dataclass(frozen=True, slots=True)
class CustomPlanBoard:
    """Every place of one shop: the main menu's plan and each users category's, enabled or not."""

    shop: CustomPlanView
    by_category: dict[int, CustomPlanView] = field(default_factory=dict)

    def taken_places(self) -> set[str]:
        views = [self.shop, *self.by_category.values()]
        return {view.place for view in views if view.enabled}

    def enabled_category_ids(self) -> set[int]:
        return {cid for cid, view in self.by_category.items() if view.enabled}


@dataclass(slots=True)
class CustomPlanInput:
    """A validated custom plan form."""

    category_id: int | None
    position: str
    terms: CustomTerms
    template_id: int | None = None
    group_ids: list[int] = field(default_factory=list)


def parse_place(raw: object) -> int | None:
    """``"shop"`` -> None (the main menu), a category id -> that id; ValueError otherwise."""
    text = str(raw or "").strip()
    if text in {"", SHOP_PLACE}:
        return None
    if not text.isdigit() or len(text) > 10:
        raise ValueError(PLACE_NOT_FOUND)
    return int(text)


def _bounded(raw: object, *, label: str, minimum: int, maximum: int) -> int:
    try:
        value = parse_optional_int(str(raw or ""))
    except (ValueError, OverflowError):
        raise ValueError(f"{label}: عدد معتبر وارد کنید") from None
    if value is None:
        raise ValueError(f"{label} را وارد کنید")
    if not minimum <= value <= maximum:
        raise ValueError(f"{label} باید بین {minimum} تا {maximum} باشد")
    return value


def _parse_terms(form: Mapping[str, object]) -> CustomTerms:
    values = {
        attr: _bounded(form.get(name), label=label, minimum=low, maximum=high)
        for name, (attr, label, low, high) in _NUMBERS.items()
    }
    if values["max_gb"] < values["min_gb"]:
        raise ValueError("حداکثر حجم نمی‌تواند کمتر از حداقل حجم باشد")
    if values["max_days"] < values["min_days"]:
        raise ValueError("حداکثر مدت نمی‌تواند کمتر از حداقل مدت باشد")
    return CustomTerms(**values)


def parse_custom_plan_form(
    form: Mapping[str, object], *, group_ids: Sequence[int], template_only: bool = False
) -> CustomPlanInput:
    """Validate the custom plan form; ValueError with a message the panel shows as is."""
    category_id = parse_place(form.get("place"))
    position = str(form.get("custom_position") or CUSTOM_POSITION_BOTTOM)
    if position not in CUSTOM_POSITIONS:
        raise ValueError("جای دکمهٔ پلن دلخواه نامعتبر است")
    terms = _parse_terms(form)
    if template_only or str(form.get("mode") or "") == "template":
        if not str(form.get("custom_plan_template_id") or "").strip():
            raise ValueError(TEMPLATE_REQUIRED)
        template_id = _bounded(form.get("custom_plan_template_id"), label="تمپلیت", minimum=1, maximum=2**31 - 1)
        return CustomPlanInput(category_id, position, terms, template_id=template_id)
    if not group_ids:
        raise ValueError(GROUPS_REQUIRED)
    return CustomPlanInput(category_id, position, terms, group_ids=sorted(set(int(g) for g in group_ids)))


def _owner_clause(column, shop_id: int | None):
    return column.is_(None) if shop_id is None else column == int(shop_id)


def _category_view(category: PlanCategory, row: PlanCategorySales | None, ui: dict, shop_link: CustomLink) -> CustomPlanView:
    merged = dict(ui)
    if row is not None:
        for attr, column in _ROW_COLUMNS.items():
            value = getattr(row, column)
            if value is not None:
                merged[_SETTING_OF[attr]] = str(value)
    own_link = row is not None and bool(row.custom_template_id or (row.custom_group_ids or "").strip())
    link = (
        CustomLink(row.custom_template_id, None if row.custom_template_id else row.custom_group_ids)
        if own_link
        else shop_link
    )
    position = row.custom_position if row is not None and row.custom_position in CUSTOM_POSITIONS else CUSTOM_POSITION_BOTTOM
    return CustomPlanView(category, bool(row and row.custom_enabled), position, custom_terms(merged), link)


async def custom_plan_board(
    session: AsyncSession, ui: dict, *, shop_id: int | None, categories: Sequence[PlanCategory]
) -> CustomPlanBoard:
    """The shop's custom plan in every place; ``categories`` must already be the shop's own.

    Two queries whatever the category count: the shop's own link and the category rows.
    """
    shop_link = await custom_link(session, CustomScope(ui=dict(ui)), shop_id=shop_id)
    shop = CustomPlanView(None, on(ui.get("custom_plan_enabled")), CUSTOM_POSITION_BOTTOM, custom_terms(ui), shop_link)
    users = [c for c in categories if _is_users_of(c, shop_id)]
    if not users:
        return CustomPlanBoard(shop=shop)
    rows = await session.scalars(
        select(PlanCategorySales).where(PlanCategorySales.category_id.in_([int(c.id) for c in users]))
    )
    by_id = {int(row.category_id): row for row in rows.all()}
    return CustomPlanBoard(
        shop=shop,
        by_category={int(c.id): _category_view(c, by_id.get(int(c.id)), ui, shop_link) for c in users},
    )


def _is_users_of(category: PlanCategory, shop_id: int | None) -> bool:
    """A users category of the shop, switched on or off (an off category still holds its plan)."""
    owner = category.owner_reseller_id
    same_shop = owner is None if shop_id is None else int(owner or 0) == int(shop_id)
    return same_shop and normalize_audience(category.audience) == AUDIENCE_USERS


async def _owned_users_category(
    session: AsyncSession, category_id: int, *, shop_id: int | None, active: bool
) -> PlanCategory:
    category = await session.get(PlanCategory, int(category_id))
    ok = is_users_category_of_shop(category, shop_id) if active else (category is not None and _is_users_of(category, shop_id))
    if not ok:
        raise ValueError(PLACE_NOT_FOUND)
    return category


async def _category_row(session: AsyncSession, category_id: int) -> PlanCategorySales:
    row = await session.get(PlanCategorySales, int(category_id))
    if row is None:
        row = PlanCategorySales(category_id=int(category_id))
        session.add(row)
    return row


async def _place_enabled(session: AsyncSession, ui: dict, category_id: int | None) -> bool:
    if category_id is None:
        return on(ui.get("custom_plan_enabled"))
    row = await session.get(PlanCategorySales, int(category_id))
    return bool(row and row.custom_enabled)


def _shop_values(data: CustomPlanInput) -> dict[str, str]:
    values = {name: str(getattr(data.terms, attr)) for name, (attr, *_rest) in _NUMBERS.items()}
    values["custom_plan_enabled"] = "1"
    values["custom_plan_template_id"] = str(data.template_id or "")
    values["custom_plan_group_ids"] = "" if data.template_id else ",".join(str(g) for g in data.group_ids)
    return values


async def _write_category(session: AsyncSession, data: CustomPlanInput) -> None:
    row = await _category_row(session, int(data.category_id))
    row.custom_enabled = True
    row.custom_position = data.position
    for attr, column in _ROW_COLUMNS.items():
        setattr(row, column, getattr(data.terms, attr))
    row.custom_template_id = data.template_id
    row.custom_group_ids = None if data.template_id else (",".join(str(g) for g in data.group_ids) or None)


async def _move_sold_services(
    session: AsyncSession, *, shop_id: int | None, source: int | None, target: int | None
) -> int:
    """Move the per-order plans sold in ``source`` (None: the main menu) to ``target``."""
    custom_plan_ids = select(Order.plan_id).where(Order.note == CUSTOM_ORDER_NOTE, Order.plan_id.is_not(None))
    in_source = Plan.category_id.is_(None) if source is None else Plan.category_id == int(source)
    result = await session.execute(
        update(Plan)
        .where(
            _owner_clause(Plan.owner_reseller_id, shop_id),
            Plan.is_active.is_(False),
            Plan.is_trial.is_(False),
            in_source,
            Plan.id.in_(custom_plan_ids),
        )
        .values(category_id=target)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)


@dataclass(frozen=True, slots=True)
class SaveResult:
    moved: bool
    moved_services: int


async def save_custom_plan(
    session: AsyncSession,
    ui: dict,
    data: CustomPlanInput,
    *,
    shop_id: int | None,
    source: int | None | str = "new",
    extra_settings: Mapping[str, str] | None = None,
) -> SaveResult:
    """Store ``data`` in its place and switch it on, in one commit.

    ``source`` is the place the edited plan lived in (None: the main menu, a category id), or
    ``"new"`` when the staff creates one. A place that already sells another custom plan is
    refused. When the place changes, the old place stops selling and its sold services follow.
    ``extra_settings`` are shop settings saved with it (button colour, service naming).
    """
    if data.category_id is not None:
        await _owned_users_category(session, data.category_id, shop_id=shop_id, active=True)
    is_new = source == "new"
    if not is_new and source is not None:
        await _owned_users_category(session, int(source), shop_id=shop_id, active=False)
    moved = not is_new and source != data.category_id
    if (is_new or moved) and await _place_enabled(session, ui, data.category_id):
        raise ValueError(PLACE_TAKEN)
    if not is_new and not await _place_enabled(session, ui, source):
        raise ValueError(NOT_FOUND)
    settings: dict[str, str] = dict(extra_settings or {})
    if data.category_id is None:
        settings.update(_shop_values(data))
    else:
        await _write_category(session, data)
    moved_services = 0
    if moved:
        if source is None:
            settings["custom_plan_enabled"] = "0"
        else:
            (await _category_row(session, int(source))).custom_enabled = False
        moved_services = await _move_sold_services(session, shop_id=shop_id, source=source, target=data.category_id)
    if settings:
        await set_settings_bulk(session, settings, reseller_id=shop_id)
    else:
        await session.commit()
    return SaveResult(moved=moved, moved_services=moved_services)


async def remove_custom_plan(session: AsyncSession, ui: dict, *, shop_id: int | None, category_id: int | None) -> None:
    """Stop selling the custom plan of one place; its terms and sold services stay as they are."""
    if category_id is None:
        await set_settings_bulk(session, {"custom_plan_enabled": "0"}, reseller_id=shop_id)
        return
    await _owned_users_category(session, category_id, shop_id=shop_id, active=False)
    row = await session.get(PlanCategorySales, int(category_id))
    if row is not None:
        row.custom_enabled = False
    await session.commit()

