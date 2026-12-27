"""Owner form for one representative's own PAYG prices on the reseller edit page."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerPlan, ResellerProfile
from app.services.payg_pricing import PaygPriceError, rates_from_plan
from app.services.platform_identity import is_explicit_owner_staff
from app.services.reseller_plan_payg import is_payg_plan
from app.services.shop_payg_price_notice import notify_price_change
from app.services.shop_payg_prices import (
    PAYG_ONLY,
    PRICE_LABELS,
    ShopPrices,
    assert_may_have_prices,
    checked_price,
    package_rates,
    price_history,
    priced_fields,
    set_shop_prices,
    shop_prices,
)

SAVED = "نرخ نماینده ذخیره شد"
UNCHANGED = "نرخ نماینده همین بود"
OWNER_ONLY = "نرخ نماینده را فقط مالک عوض می‌کند"
NOT_FOUND = "نماینده یافت نشد"


def _back(user_id: int, *, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"err={quote(err)}" if err else f"ok={quote(ok)}"
    return RedirectResponse(f"/resellers?edit={int(user_id)}&{query}", status_code=303)


def prices_from_form(form: Mapping[str, Any], current: ShopPrices) -> ShopPrices:
    """The submitted prices; one the form did not show keeps its value."""
    sent = {name: checked_price(form[f"own_{name}"], label) for name, label in PRICE_LABELS.items() if f"own_{name}" in form}
    return replace(current, **sent)


def first_prices_from_form(form: Mapping[str, Any], plan: ResellerPlan, staff: Mapping[str, Any]) -> ShopPrices | None:
    """The gigabyte price typed while making a representative; ``None`` when the package's price applies."""
    price = checked_price(form.get("own_price_per_gb"), PRICE_LABELS["price_per_gb"])
    if price is None:
        return None
    if not is_explicit_owner_staff(dict(staff)):
        raise ValueError(OWNER_ONLY)
    if not is_payg_plan(plan):
        raise ValueError(PAYG_ONLY)
    if "price_per_gb" not in priced_fields(rates_from_plan(plan)):
        raise ValueError("این بسته هزینهٔ هر گیگ را حساب نمی‌کند")
    return ShopPrices(price_per_gb=price)


async def own_price_context(session: AsyncSession, profile: ResellerProfile, staff: Mapping[str, Any]) -> dict | None:
    """What the price section of the edit page shows; ``None`` where the owner cannot set prices."""
    try:
        assert_may_have_prices(profile)
        package = await package_rates(session, profile)
    except (ValueError, PaygPriceError):
        return None
    prices = await shop_prices(session, int(profile.user_id))
    return {
        "can_edit": is_explicit_owner_staff(dict(staff)),
        "fields": [
            {"name": name, "label": PRICE_LABELS[name], "value": getattr(prices, name), "package": getattr(package, name)}
            for name in priced_fields(package)
        ],
        "bills_usage": package.bills_usage,
        "history": await price_history(session, int(profile.user_id)),
    }


def register_shop_payg_price_pages(app: FastAPI, *, require_admin: Callable, get_db: Callable) -> None:
    @app.post("/resellers/{user_id}/payg-prices")
    async def shop_payg_prices_save(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        if not is_explicit_owner_staff(staff):
            return _back(user_id, err=OWNER_ONLY)
        profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(user_id)))
        if profile is None:
            return _back(user_id, err=NOT_FOUND)
        form = await request.form()
        try:
            prices = prices_from_form(form, await shop_prices(session, int(user_id)))
            changed = await set_shop_prices(session, profile, prices, actor=str(staff.get("username") or "owner"))
        except ValueError as exc:
            return _back(user_id, err=str(exc))
        if changed:
            await notify_price_change(session, profile)
        return _back(user_id, ok=SAVED if changed else UNCHANGED)
