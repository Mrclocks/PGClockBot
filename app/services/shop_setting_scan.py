"""Which shops saved a value for one setting: how a job finds the shops it has work for."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerSetting

ON_VALUES = ("1", "true", "yes", "on")
SHOP_SCAN_PAGE = 2000


async def shops_with_setting(
    session: AsyncSession, key: str, *, only: Iterable[str] = (), except_for: Iterable[str] = ()
) -> list[int]:
    """Every shop whose own ``key`` is one of ``only`` (or none of ``except_for``), read in keyset pages."""
    query = select(ResellerSetting.reseller_user_id).where(ResellerSetting.key == key)
    if only:
        query = query.where(ResellerSetting.value.in_(tuple(only)))
    if except_for:
        query = query.where(ResellerSetting.value.not_in(tuple(except_for)))
    query = query.order_by(ResellerSetting.reseller_user_id).limit(SHOP_SCAN_PAGE)
    shops: list[int] = []
    after_id = 0
    while True:
        page = list((await session.scalars(query.where(ResellerSetting.reseller_user_id > after_id))).all())
        shops.extend(int(shop_id) for shop_id in page)
        if len(page) < SHOP_SCAN_PAGE:
            return shops
        after_id = int(page[-1])
