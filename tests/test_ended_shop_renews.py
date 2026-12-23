"""A representative whose subscription ran out can renew it from every place that offers it."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.api.miniapp_reseller import register_miniapp_reseller
from app.bot.handlers import reseller as reseller_handlers
from app.bot.handlers import reseller_package as package_handlers
from app.db.models import AccountHold, BotUser, Order, OrderStatus, PgAdminSubscription, ResellerProfile
from app.services.miniapp_shop import MiniScope
from app.services.pg_admin_subscription import run_subscription_expiry_tick
from app.services.reseller_access import load_reseller_actor
from app.services.reseller_package_orders import apply_package_order, create_package_order
from app.services.reseller_shop_gates import SHOP_INACTIVE
from tests import test_reseller_package_bot as package_bot


class EndedShopBase(package_bot.ResellerPackageBotTests):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pg.reset_admin_usage = AsyncMock(return_value={})
        self.bot_states: list[bool] = []

        async def remember(profile: ResellerProfile) -> None:
            self.bot_states.append(bool(profile.is_active))

        self.bot_sync = AsyncMock(side_effect=remember)
        for target in (
            patch("app.services.reseller_bots.sync_reseller_bot_runtime", self.bot_sync),
            patch("app.services.subscription_notices.notify_subscription_ended", AsyncMock()),
        ):
            target.start()
            self.addCleanup(target.stop)

    async def end(self) -> None:
        sub = await self.session.scalar(select(PgAdminSubscription))
        sub.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        await self.session.commit()
        await run_subscription_expiry_tick(self.session)
        self.session.expire_all()

    async def profile(self) -> ResellerProfile:
        self.session.expire_all()
        return await self.session.get(ResellerProfile, 1)

    async def hold(self) -> None:
        self.session.add(AccountHold(kind="shop", target_user_id=3, pg_admin_username="shop3", status="held",
                                     reason="x", actor="owner"))
        await self.session.commit()


class EndedShopRenewsTests(EndedShopBase):
    async def test_renews_from_the_platform_bot(self) -> None:
        await self.end()
        self.assertFalse((await self.profile()).is_active)
        await self.tap(reseller_handlers.res_renew, "res:renew")
        self.assertIn("res:pkg:ok:1:5", package_bot.buttons(self.edit.await_args.kwargs["reply_markup"]))
        await self.tap(package_handlers.res_package_pay, "res:pkg:ok:1:5")
        self.assertTrue((await self.profile()).is_active)
        self.assertEqual(await self.wallet(), 900_000)

    async def test_the_shop_bot_stops_and_starts_with_the_shop(self) -> None:
        await self.end()
        await self.tap(package_handlers.res_package_pay, "res:pkg:ok:1:5")
        self.assertEqual(self.bot_states, [False, True])

    async def test_login_card_of_an_ended_shop_leads_to_the_renewal(self) -> None:
        await self.end()
        await self.tap(reseller_handlers.res_creds, "res:creds")
        self.assertIn("nv:res:ra:res_renew", package_bot.buttons(self.edit.await_args.kwargs["reply_markup"]))

    async def test_the_full_shop_panel_stays_closed(self) -> None:
        await self.end()
        owner = await self.session.get(BotUser, 3)
        self.assertEqual(
            await load_reseller_actor(self.session, owner, is_reseller_bot=True, reseller_owner_id=3), (None, None),
        )

    async def test_a_shop_switched_off_by_the_operator_cannot_renew(self) -> None:
        (await self.profile()).is_active = False
        await self.session.commit()
        await self.tap(reseller_handlers.res_renew, "res:renew")
        self.edit.assert_not_awaited()

    async def test_a_held_shop_is_not_charged_for_a_renewal_that_would_not_open_it(self) -> None:
        await self.end()
        await self.hold()
        await self.tap(package_handlers.res_package_pay, "res:pkg:ok:1:5")
        self.assertEqual(await self.wallet(), 1_000_000)


class EndedShopOrderTests(EndedShopBase):
    async def order(self) -> Order:
        return await create_package_order(
            self.session, profile=await self.profile(), owner=await self.session.get(BotUser, 3),
            plan_id=1, generation=5,
        )

    async def test_card_payment_for_an_ended_shop_renews_it(self) -> None:
        await self.end()
        order = await self.order()
        order.status = OrderStatus.PAID.value
        await self.session.commit()
        order = await apply_package_order(self.session, order)
        self.assertEqual(order.status, OrderStatus.DELIVERED.value)
        self.assertTrue((await self.profile()).is_active)

    async def test_a_payment_approved_after_the_end_still_renews(self) -> None:
        order = await self.order()
        order_id = int(order.id)
        await self.end()
        order = await self.session.get(Order, order_id)
        order.status = OrderStatus.PAID.value
        await self.session.commit()
        await apply_package_order(self.session, order)
        self.assertTrue((await self.profile()).is_active)

    async def test_an_operator_switched_off_shop_gets_no_order(self) -> None:
        (await self.profile()).is_active = False
        await self.session.commit()
        with self.assertRaisesRegex(ValueError, SHOP_INACTIVE):
            await self.order()


class EndedShopMiniAppTests(EndedShopBase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        app = FastAPI()

        async def db():
            yield self.session

        register_miniapp_reseller(app, get_db=db)

        async def load_user(_session, _request) -> BotUser:
            return await self.session.get(BotUser, 3)

        for target in (
            patch("app.api.miniapp_reseller.load_mini_user", AsyncMock(side_effect=load_user)),
            patch("app.api.miniapp_reseller.mini_scope", side_effect=lambda _request: MiniScope()),
        ):
            target.start()
            self.addCleanup(target.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def test_renews_and_still_refuses_extras_before_that(self) -> None:
        await self.end()
        data = (await self.client.get("/api/mini/reseller/subscription")).json()
        self.assertEqual((data["status"], data["renew_total"]), ("expired", 100_000))
        extra = await self.client.post("/api/mini/reseller/extra", json={"kind": "gb", "amount": 1, "generation": 5})
        self.assertEqual(extra.status_code, 400)
        renewed = await self.client.post("/api/mini/reseller/renew", json={"generation": 5})
        self.assertEqual(renewed.status_code, 200, renewed.text)
        self.assertTrue((await self.profile()).is_active)

