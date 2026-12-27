"""PAYG prices the owner sets for one representative, above the prices of its package.

Each save adds a row, so the newest row is in force and the older ones are the history. An
empty price means the package's price. The package still decides what is billed (volume,
users or both, at creation or by usage); these rows only change how much it costs.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerPlan, ResellerProfile, ShopPaygPrice, ShopRateNotice
from app.services.formatting import format_toman
from app.services.numbers import parse_int
from app.services.payg_pricing import BASIS_USER, MAX_PRICE, PaygRates, child_plan_id_of, rates_from_plan
from app.services.reseller_plan_payg import is_payg_plan

HISTORY_LIMIT = 10
NEW_SHOP = "نمایندگی تازه"
PAYG_ONLY = "نرخ اختصاصی فقط برای نمایندهٔ مصرفی (PAYG) است"
PRICED_BY_PARENT = "نرخ این زیرنماینده را نمایندهٔ بالادستش تعیین کرده است"
PRICE_LABELS = {"price_per_gb": "هر گیگ", "user_price": "هر کاربر", "unlimited_price": "کاربر نامحدود"}


@dataclass(frozen=True, slots=True)
class ShopPrices:
    """The representative's own prices in toman; ``None`` follows the package."""

    price_per_gb: int | None = None
    user_price: int | None = None
    unlimited_price: int | None = None

    @property
    def is_empty(self) -> bool:
        return self == PACKAGE_PRICES

    def over(self, rates: PaygRates) -> PaygRates:
        """``rates`` of the package with the representative's own prices in place."""
        own = {name: value for name in PRICE_LABELS if (value := getattr(self, name)) is not None}
        return replace(rates, **own)


PACKAGE_PRICES = ShopPrices()


@dataclass(frozen=True, slots=True)
class PriceChange:
    """One line of the history."""

    label: str
    old: int | None
    new: int | None
    changed_by: str
    created_at: datetime | None

    @staticmethod
    def text_of(value: int | None) -> str:
        return "قیمت بسته" if value is None else format_toman(value)

    @property
    def text(self) -> str:
        return f"{self.label}: {self.text_of(self.old)} ← {self.text_of(self.new)}"


def _prices_of(row: ShopPaygPrice | None) -> ShopPrices:
    return PACKAGE_PRICES if row is None else ShopPrices(row.price_per_gb, row.user_price, row.unlimited_price)


def checked_price(raw: object, label: str) -> int | None:
    """A typed price; empty means the package's price. Raises ``ValueError`` (safe to show)."""
    text = str(raw if raw is not None else "").strip()
    if not text:
        return None
    try:
        value = parse_int(text)
    except ValueError:
        raise ValueError(f"«{label}» باید عدد باشد") from None
    if not 0 < value <= MAX_PRICE:
        raise ValueError(f"«{label}» باید بیشتر از صفر باشد؛ برای برگشت به قیمت بسته خالی بگذارید")
    return value


async def _latest(session: AsyncSession, shop_id: int) -> ShopPaygPrice | None:
    return await session.scalar(
        select(ShopPaygPrice).where(ShopPaygPrice.shop_id == int(shop_id)).order_by(ShopPaygPrice.id.desc()).limit(1)
    )


async def shop_prices(session: AsyncSession, shop_id: int) -> ShopPrices:
    return _prices_of(await _latest(session, shop_id))


async def prices_of_shops(session: AsyncSession, shop_ids: Collection[int]) -> dict[int, ShopPrices]:
    """The own prices in force of many shops in one read; a shop without any is left out."""
    if not shop_ids:
        return {}
    newest = select(func.max(ShopPaygPrice.id)).where(ShopPaygPrice.shop_id.in_(shop_ids)).group_by(ShopPaygPrice.shop_id)
    rows = await session.scalars(select(ShopPaygPrice).where(ShopPaygPrice.id.in_(newest)))
    return {int(row.shop_id): _prices_of(row) for row in rows}


async def package_rates(session: AsyncSession, profile: ResellerProfile) -> PaygRates:
    """The prices of the representative's package, without its own ones."""
    return rates_from_plan(await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None)


def priced_fields(rates: PaygRates) -> tuple[str, ...]:
    """Which prices matter for a package: what it does not bill is not asked for."""
    fields = [] if rates.basis == BASIS_USER else ["price_per_gb"]
    if rates.charges_users:
        fields.append("user_price")
    if rates.charges_traffic or (rates.charges_users and rates.user_price_per_30d):
        fields.append("unlimited_price")
    return tuple(fields)


def assert_may_have_prices(profile: ResellerProfile) -> None:
    if str(profile.billing_mode or "").strip().lower() != "payg":
        raise ValueError(PAYG_ONLY)
    if child_plan_id_of(profile) is not None:
        raise ValueError(PRICED_BY_PARENT)


def may_have_prices(profile: ResellerProfile) -> bool:
    try:
        assert_may_have_prices(profile)
    except ValueError:
        return False
    return True


async def set_shop_prices(session: AsyncSession, profile: ResellerProfile, prices: ShopPrices, *, actor: str) -> bool:
    """Save a representative's own prices and commit; ``False`` when nothing changed.

    Only the platform owner may do this; the caller checks it. Usage before the change keeps
    its earlier price (``usage_rates``), and a sale already charged keeps its amount.
    """
    assert_may_have_prices(profile)
    for name, label in PRICE_LABELS.items():
        value = getattr(prices, name)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_PRICE):
            raise ValueError(f"«{label}» نامعتبر است")
    shop_id = int(profile.user_id)
    # One writer at a time, so the history shows every step.
    await session.execute(select(ResellerProfile.id).where(ResellerProfile.user_id == shop_id).with_for_update())
    if await shop_prices(session, shop_id) == prices:
        await session.commit()
        return False
    session.add(ShopPaygPrice(
        shop_id=shop_id, price_per_gb=prices.price_per_gb, user_price=prices.user_price,
        unlimited_price=prices.unlimited_price, changed_by=str(actor or "owner")[:128],
    ))
    await session.commit()
    return True


@dataclass(frozen=True, slots=True)
class FirstPrices:
    """The own prices a representative starts with, and who chose them."""

    prices: ShopPrices
    actor: str


def first_prices(plan: ResellerPlan | None, typed: Mapping[str, object], *, actor: str) -> FirstPrices | None:
    """Prices typed while someone becomes a representative; ``None`` when the package's prices apply.

    ``typed`` is keyed by price name. A price the package does not bill is ignored, because the
    forms hide its field and still send it. Raises ``ValueError`` (safe to show) for a bad price.
    """
    if plan is None or not is_payg_plan(plan):
        return None
    prices = ShopPrices(**{
        name: checked_price(typed.get(name), PRICE_LABELS[name]) for name in priced_fields(rates_from_plan(plan))
    })
    return None if prices.is_empty else FirstPrices(prices, str(actor or "owner")[:128])


def add_first_prices(session: AsyncSession, shop_id: int, first: FirstPrices) -> None:
    """Record them in the transaction that makes the representative, so no use is billed before them."""
    prices = first.prices
    session.add(ShopPaygPrice(
        shop_id=int(shop_id), price_per_gb=prices.price_per_gb, user_price=prices.user_price,
        unlimited_price=prices.unlimited_price, changed_by=first.actor,
    ))


def plans_by_price(plans: Iterable[ResellerPlan]) -> dict[str, list[int]]:
    """For each price, the packages that bill it: a form shows the field only for those."""
    shown: dict[str, list[int]] = {name: [] for name in PRICE_LABELS}
    for plan in plans:
        if is_payg_plan(plan):
            for name in priced_fields(rates_from_plan(plan)):
                if int(plan.id) not in shown[name]:
                    shown[name].append(int(plan.id))
    return shown


def rate_lines(plan: ResellerPlan, own: ShopPrices = PACKAGE_PRICES) -> list[str]:
    """What a new representative of ``plan`` pays, one line per price."""
    package = rates_from_plan(plan)
    rates = own.over(package)
    return [
        f"{PRICE_LABELS[name]}: {format_toman(int(getattr(rates, name)))}"
        for name in priced_fields(package) if getattr(rates, name) is not None
    ]


async def drop_own_prices(session: AsyncSession, shop_id: int) -> None:
    """A new shop of the same person starts at its package's prices; the history stays. Does not commit.

    What the earlier shop was told is forgotten too: the login message names the prices of the new one.
    """
    await session.execute(delete(ShopRateNotice).where(ShopRateNotice.shop_id == int(shop_id)))
    if not (await shop_prices(session, shop_id)).is_empty:
        session.add(ShopPaygPrice(shop_id=int(shop_id), changed_by=NEW_SHOP))


async def price_history(session: AsyncSession, shop_id: int) -> list[PriceChange]:
    """The newest changes first, one line per price that moved."""
    rows = list(await session.scalars(
        select(ShopPaygPrice).where(ShopPaygPrice.shop_id == int(shop_id))
        .order_by(ShopPaygPrice.id.desc()).limit(HISTORY_LIMIT + 1)
    ))
    changes: list[PriceChange] = []
    for index, row in enumerate(rows[:HISTORY_LIMIT]):
        before, after = _prices_of(rows[index + 1] if index + 1 < len(rows) else None), _prices_of(row)
        changes.extend(
            PriceChange(label, getattr(before, name), getattr(after, name), row.changed_by or "", row.created_at)
            for name, label in PRICE_LABELS.items() if getattr(before, name) != getattr(after, name)
        )
    return changes[:HISTORY_LIMIT]
