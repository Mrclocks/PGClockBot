"""The short state at the end of each «فروشگاه» row: how many plans, codes or rules are on.

Counts only; what a row opens and who sees it stay with ``nav_areas`` and ``marketing_nav``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    CashbackRule,
    CatalogDiscount,
    ChargeCode,
    DiscountRule,
    ChildPackage,
    Plan,
    RandomDiscount,
    ResellerPlan,
    ServiceAddonPack,
    ShopChannel,
)
from app.services.cashback import cashback_enabled
from app.services.loyalty import loyalty_enabled
from app.services.numbers import to_fa_digits
from app.services.panel_nav import CHILD_PLANS_HREF
from app.services.settings_hub import HubRow, HubSection
from app.services.shop_scope import ShopScopeError, is_platform_admin, resolve_shop_scope_id

PLANS_HREF = "/plans"
RESELLER_PLANS_HREF = "/plans?tab=resellers"
PACKS_HREF = "/plans?tab=packs"
DISCOUNTS_HREF = "/catalog-discounts"
CASHBACK_HREF = "/cashback"
CLUB_HREF = "/marketing"
CHANNEL_HREFS = ("/channels", "/shop-channels")
_DISCOUNT_HREFS = (DISCOUNTS_HREF, "/discount-rules", "/gift-codes", "/random-discounts")


def _of_shop(column: ColumnElement, shop_id: int | None) -> ColumnElement[bool]:
    return column.is_(None) if shop_id is None else column == shop_id


def _count(*where: ColumnElement[bool]) -> Select:
    return select(func.count()).where(*where)


def _count_queries(shop_id: int | None) -> dict[str, Select]:
    shop_key = shop_id or 0
    discounts = {
        "catalog": _count(CatalogDiscount.shop_key == shop_key, CatalogDiscount.is_active.is_(True),
                          or_(CatalogDiscount.ends_at.is_(None), CatalogDiscount.ends_at > func.now())),
        "rules": _count(_of_shop(DiscountRule.shop_id, shop_id), DiscountRule.enabled.is_(True)),
        "codes": _count(_of_shop(ChargeCode.reseller_id, shop_id), ChargeCode.is_active.is_(True),
                        or_(ChargeCode.expires_at.is_(None), ChargeCode.expires_at > func.now())),
        "random": _count(RandomDiscount.shop_key == shop_key, RandomDiscount.is_active.is_(True)),
    }
    return {
        "plans": _count(_of_shop(Plan.owner_reseller_id, shop_id), Plan.is_active.is_(True), Plan.is_trial.is_(False)),
        "packs": _count(_of_shop(ServiceAddonPack.owner_reseller_id, shop_id), ServiceAddonPack.is_active.is_(True)),
        "reseller_plans": _count(ResellerPlan.is_active.is_(True)),
        "child_plans": _count(ChildPackage.owner_shop_id == shop_key, ChildPackage.is_active.is_(True)),
        "cashback": _count(_of_shop(CashbackRule.shop_id, shop_id), CashbackRule.enabled.is_(True)),
        "channels": _count(ShopChannel.shop_key == shop_key, ShopChannel.status == "active"),
        **discounts,
    }


def _on(count: int) -> str:
    return f"{to_fa_digits(count)} روشن" if count else "خاموش"


async def store_values(session: AsyncSession, staff: Mapping[str, Any]) -> dict[str, str]:
    """Row address to its state; empty for someone without a shop of their own."""
    try:
        shop_id = resolve_shop_scope_id(dict(staff))
    except ShopScopeError:
        return {}
    queries = _count_queries(shop_id)
    row = (await session.execute(
        select(*(query.scalar_subquery().label(name) for name, query in queries.items()))
    )).one()._mapping
    discounts = _on(sum(int(row[name]) for name in ("catalog", "rules", "codes", "random")))
    cashback_on = await cashback_enabled(session, shop_id) and int(row["cashback"]) > 0
    return {
        PLANS_HREF: _on(row["plans"]),
        RESELLER_PLANS_HREF: _on(row["reseller_plans"]),
        CHILD_PLANS_HREF: _on(row["child_plans"]),
        PACKS_HREF: _on(row["packs"]) if row["packs"] else "",
        CASHBACK_HREF: "روشن" if cashback_on else "خاموش",
        CLUB_HREF: "روشن" if await loyalty_enabled(session, reseller_id=shop_id) else "خاموش",
        **dict.fromkeys(_DISCOUNT_HREFS, discounts),
        **{href: f"{to_fa_digits(row['channels'])} کانال" if row["channels"] else "" for href in CHANNEL_HREFS},
    }


def with_values(sections: Iterable[HubSection], values: Mapping[str, str]) -> tuple[HubSection, ...]:
    """The same list, each row carrying its state; names alone say what a «فروشگاه» row is, so it has no caption."""
    def dressed(row: HubRow) -> HubRow:
        return replace(row, description="", value=values.get(row.href, ""))

    return tuple(HubSection(s.label, tuple(dressed(row) for row in s.rows)) for s in sections)


def sells_to_resellers(staff: Mapping[str, Any]) -> bool:
    """Reseller plans belong to the platform's owner; a shop never sees their row."""
    return is_platform_admin(dict(staff))
