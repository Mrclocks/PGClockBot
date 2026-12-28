"""A representative that sells sub-representation in its bot, with one customer who has money in that shop."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from sqlalchemy import select, update

from app.db.models import BotUser, Order, ResellerApplication, ResellerProfile, Role, ShopWallet
from app.services.child_applications import open_renewal, open_request
from app.services.child_packages import PackageValues
from app.services.child_sales_fields import AUTO_KEY, SELL_KEY
from app.services.orders import pay_with_wallet
from app.services.representative_plan_fields import CHILD_SALES_KEY
from app.services.users import set_setting
from tests.test_child_packages import PackageCase

PRICE = 100_000
FUNDS = 1_000_000
SOLD = PackageValues(name="پایه", gb=50, users=10, duration_days=30, price=PRICE)


class SalesCase(PackageCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.to_buyer, self.to_shop = AsyncMock(return_value=True), AsyncMock()
        for patcher in (
            patch("app.services.child_applications.get_pg", return_value=self.panel),
            patch("app.services.child_offers.get_pg", return_value=self.panel),
            patch("app.services.child_application_decisions.get_pg", return_value=self.panel),
            patch("app.services.child_application_notices.notify_payer", self.to_buyer),
            patch("app.services.child_application_notices.notify_shop", self.to_shop),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.Session() as session:
            await set_setting(session, CHILD_SALES_KEY, "1", reseller_id=0)
            for member in (self.parent, self.other):
                await set_setting(session, SELL_KEY, "1", reseller_id=member.shop_id)
        self.offer = await self.package(SOLD)
        self.buyer = await self.customer(501)

    async def customer(self, telegram_id: int, shop_id: int | None = None, funds: int = FUNDS) -> int:
        shop_id = shop_id or self.parent.shop_id
        async with self.Session() as session:
            user = BotUser(
                telegram_id=telegram_id, role=Role.USER.value, full_name=f"مشتری {telegram_id}",
                referral_code=f"c{telegram_id}", reseller_id=shop_id,
            )
            session.add(user)
            await session.flush()
            session.add(ShopWallet(user_id=user.id, reseller_id=shop_id, balance=funds))
            await session.commit()
            return int(user.id)

    async def automatic(self) -> None:
        async with self.Session() as session:
            await set_setting(session, AUTO_KEY, "1", reseller_id=self.parent.shop_id)

    async def ask(self, buyer: int | None = None, package_id: int | None = None, **extra) -> int:
        async with self.Session() as session:
            user = await session.get(BotUser, buyer or self.buyer)
            app, _order = await open_request(session, user, self.parent.shop_id, package_id or self.offer, **extra)
            return int(app.id)

    async def ask_renewal(self, buyer: int | None = None) -> int:
        async with self.Session() as session:
            user = await session.get(BotUser, buyer or self.buyer)
            app, _order = await open_renewal(session, user, self.parent.shop_id)
            return int(app.id)

    async def pay(self, app_id: int) -> None:
        async with self.Session() as session:
            app = await session.get(ResellerApplication, app_id)
            await pay_with_wallet(session, await session.get(Order, app.order_id), await session.get(BotUser, app.user_id))

    async def app(self, app_id: int) -> ResellerApplication:
        async with self.Session() as session:
            return await session.get(ResellerApplication, app_id)

    async def funds(self, buyer: int | None = None, shop_id: int | None = None) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(ShopWallet.balance).where(
                ShopWallet.user_id == (buyer or self.buyer), ShopWallet.reseller_id == (shop_id or self.parent.shop_id)
            )) or 0)

    async def shop_of(self, user_id: int | None = None) -> ResellerProfile | None:
        async with self.Session() as session:
            return await session.scalar(select(ResellerProfile).where(
                ResellerProfile.user_id == (user_id or self.buyer), ResellerProfile.is_active.is_(True)
            ))

    async def put(self, model, row_id: int, **values) -> None:
        async with self.Session() as session:
            await session.execute(update(model).where(model.id == row_id).values(**values))
            await session.commit()
