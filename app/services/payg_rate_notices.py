"""Telling representatives that what they pay has changed, with the earlier price beside the new one.

Every representative has one row with the prices it was last told. A price can change for one
shop (its own price) or for all shops of a package, from any screen, so the change is found by
comparing the prices in force with that row instead of asking every screen to announce it. A
change waits ``SETTLE`` first, so a mistyped price corrected at once is never announced.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChildPricePlan, ResellerPlan, ResellerProfile, ShopRateNotice
from app.services.billing import is_billing_enabled
from app.services.billing_alerts import notify_reseller
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_toman
from app.services.payg_pricing import PaygPriceError, PaygRates, child_plan_id_of, rates_from_plan
from app.services.shop_payg_prices import PACKAGE_PRICES, PRICE_LABELS, priced_fields, prices_of_shops
from app.services.staff_notice_card import NoticeCard, NoticeRow
from app.services.users import get_setting, on

logger = logging.getLogger(__name__)

SETTING_PRICE_NOTICE = "billing_price_notice"
SETTLE = timedelta(minutes=2)
SHOPS_PER_READ = 500
NOTICES_PER_RUN = 20
SEND_GAP_SECONDS = 0.1
FORBIDDEN = "ممنوع"

_PRICE_ICONS = {"price_per_gb": "📊", "user_price": "👤", "unlimited_price": "♾"}


@dataclass(frozen=True, slots=True)
class ShopRates:
    """The prices in force for one shop and the price list they come from."""

    source: str
    rates: PaygRates

    @property
    def text(self) -> str:
        """The prices as stored in the row: only the ones this package bills."""
        return json.dumps({name: getattr(self.rates, name) for name in priced_fields(self.rates)}, sort_keys=True)


async def notices_enabled(session: AsyncSession) -> bool:
    return on(await get_setting(session, SETTING_PRICE_NOTICE, "1")) and await is_billing_enabled(session)


async def _price_lists(session: AsyncSession, model: type, ids: set[int]) -> dict[int, PaygRates]:
    lists: dict[int, PaygRates] = {}
    if not ids:
        return lists
    for plan in await session.scalars(select(model).where(model.id.in_(ids))):
        try:
            lists[int(plan.id)] = rates_from_plan(plan)
        except PaygPriceError:
            logger.warning("price list %s of %s is not usable", plan.id, model.__tablename__)
    return lists


async def rates_in_force(session: AsyncSession, profiles: Iterable[ResellerProfile]) -> dict[int, ShopRates]:
    """What each PAYG shop pays now, by shop id; a shop without a usable price list is left out."""
    shops = [one for one in profiles if str(one.billing_mode or "").strip().lower() == "payg"]
    packages = await _price_lists(session, ResellerPlan, {int(one.plan_id) for one in shops if one.plan_id})
    children = await _price_lists(session, ChildPricePlan, {c for one in shops if (c := child_plan_id_of(one))})
    own = await prices_of_shops(session, [int(one.user_id) for one in shops])
    found: dict[int, ShopRates] = {}
    for one in shops:
        shop_id, child_id = int(one.user_id), child_plan_id_of(one)
        if child_id is not None:
            if child_id in children:
                found[shop_id] = ShopRates(f"parent:{child_id}", children[child_id])
        elif one.plan_id and int(one.plan_id) in packages:
            prices = own.get(shop_id, PACKAGE_PRICES)
            found[shop_id] = ShopRates(f"package:{int(one.plan_id)}", prices.over(packages[int(one.plan_id)]))
    return found


def _price_text(value: object) -> str:
    return FORBIDDEN if value is None else format_toman(int(value))


def rate_notice(now: ShopRates, told: str | None) -> NoticeCard:
    """The message: every price that changed as «old ← new», the others as they are."""
    before = json.loads(told) if told else {}
    rows = []
    for name in priced_fields(now.rates):
        value = getattr(now.rates, name)
        text = _price_text(value)
        if name in before and before[name] != value:
            text = f"{_price_text(before[name])} ← {text}"
        rows.append(NoticeRow(_PRICE_ICONS[name], PRICE_LABELS[name], text))
    note = "مصرف قبل از تغییر با نرخ قبلی حساب می‌شود." if now.rates.bills_usage else "از فروش بعدی حساب می‌شود."
    return NoticeCard("💱 نرخ شما تغییر کرد", rows, notes=[note])


async def _remember(session: AsyncSession, shop_id: int, now: ShopRates, *, told: str | None) -> bool:
    """Record ``now`` as told; ``True`` only for the one caller that replaced ``told``. No commit."""
    if told is None:
        added = await session.execute(
            insert(ShopRateNotice).values(shop_id=shop_id, source=now.source, told=now.text)
            .on_conflict_do_nothing(index_elements=["shop_id"])
        )
        return added.rowcount == 1
    changed = await session.execute(
        update(ShopRateNotice).where(ShopRateNotice.shop_id == shop_id, ShopRateNotice.told == told)
        .values(source=now.source, told=now.text, pending=None, pending_since=None, updated_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    return changed.rowcount == 1


async def _tell(session: AsyncSession, profile: ResellerProfile, now: ShopRates, told: str | None) -> bool:
    """Claim the change, commit, then send it: a repeated run finds it told already."""
    claimed = await _remember(session, int(profile.user_id), now, told=told)
    await session.commit()
    return claimed and await notify_reseller(session, profile, rate_notice(now, told))


async def notify_price_change(session: AsyncSession, profile: ResellerProfile) -> None:
    """Tell one representative right after its own prices were saved; a failed send is only logged."""
    shop_id = int(profile.user_id)
    try:
        now = (await rates_in_force(session, [profile])).get(shop_id)
        row = await session.scalar(
            select(ShopRateNotice).where(ShopRateNotice.shop_id == shop_id).execution_options(populate_existing=True)
        )
        if now is None or (row is not None and row.told == now.text):
            return
        told = row.told if row is not None else None
        if await notices_enabled(session):
            await _tell(session, profile, now, told)
        else:
            await _remember(session, shop_id, now, told=told)
            await session.commit()
    except Exception:  # noqa: BLE001 - the price is saved; Telegram or the shop's bot may be unreachable
        logger.warning("price change notice failed reseller=%s", shop_id, exc_info=True)
        await rollback_quiet(session)


async def _settle(session: AsyncSession, row: ShopRateNotice, now: ShopRates, at: datetime) -> bool:
    """Note a change that is not told yet; ``True`` once it has stayed the same for ``SETTLE``."""
    if row.pending == now.text and row.pending_since is not None:
        return row.pending_since <= at - SETTLE
    row.pending, row.pending_since = now.text, at
    return False


async def _read_page(
    session: AsyncSession, profiles: list[ResellerProfile], at: datetime, *, enabled: bool
) -> list[tuple[int, ShopRates, str]]:
    """Compare one page of shops with what they were told; returns the changes to tell now, and commits."""
    current = await rates_in_force(session, profiles)
    rows = {int(row.shop_id): row for row in await session.scalars(
        select(ShopRateNotice).where(ShopRateNotice.shop_id.in_(current)).execution_options(populate_existing=True)
    )}
    due: list[tuple[int, ShopRates, str]] = []
    for shop_id, now in current.items():
        row = rows.get(shop_id)
        if row is None:
            await _remember(session, shop_id, now, told=None)
        elif row.told == now.text:
            if row.pending is not None or row.source != now.source:
                row.source, row.pending, row.pending_since = now.source, None, None
        elif row.source != now.source or not enabled:
            await _remember(session, shop_id, now, told=row.told)
        elif await _settle(session, row, now, at):
            due.append((shop_id, now, row.told))
    await session.commit()
    return due


async def run_rate_notices(session: AsyncSession, *, at: datetime | None = None, gap: float = SEND_GAP_SECONDS) -> int:
    """Find changed prices and tell a limited number of representatives; the rest wait for the next run."""
    moment, enabled = at or datetime.now(timezone.utc), await notices_enabled(session)
    due: list[tuple[int, ShopRates, str]] = []
    last_id = 0
    while True:
        page = list(await session.scalars(
            select(ResellerProfile).where(ResellerProfile.id > last_id, ResellerProfile.billing_mode == "payg")
            .order_by(ResellerProfile.id).limit(SHOPS_PER_READ)
        ))
        if not page:
            break
        last_id = int(page[-1].id)
        due.extend(await _read_page(session, page, moment, enabled=enabled))
    sent = 0
    for shop_id, now, told in due[:NOTICES_PER_RUN]:
        try:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
            if profile is not None and await _tell(session, profile, now, told):
                sent += 1
        except Exception:  # noqa: BLE001 - one unreachable representative must not stop the others
            logger.warning("price change notice failed reseller=%s", shop_id, exc_info=True)
            await rollback_quiet(session)
        await asyncio.sleep(gap)
    return sent
