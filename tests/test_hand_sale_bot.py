"""«فروش دستی» in the bots: receipt, plan and account in a few taps, one account per deposit, and its link."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from sqlalchemy import update

from app.db.models import Plan, ResellerProfile
from tests.test_deposit_bot import USE, DepositBotCase
from tests.test_hand_sale import RIGHTS, FakePanel
from tests.test_trust_bot import OTHER, SHOP

PLAN, FOREIGN = 61, 62
PRICE = 300_000
PHOTO_ONLY = "شماره پیگیری: ۷۷۸۸۹۹"


class HandSaleBotTests(DepositBotCase):
    async def prepare(self, rights: dict[str, bool] = RIGHTS) -> None:
        self.panel = FakePanel()
        staff = {"role": "reseller", "bot_user_id": SHOP, "permissions": USE.split(","), "username": "ربات", "pg_user_actions": rights}
        self.photo = AsyncMock(return_value=True)
        for target, value in (
            ("app.bot.handlers.deposit_delivery_bot.shop_bot_panel_staff", AsyncMock(return_value=staff)),
            ("app.bot.handlers.deposit_sale_bot.send_subscription_qr_photo", self.photo),
            ("app.services.pasarguard.get_pg_for_reseller", AsyncMock(return_value=self.panel)),
            ("app.services.service_import.get_pg_for_reseller", AsyncMock(return_value=self.panel)),
            ("app.services.plan_user_create.assert_provision_create", AsyncMock()),
            ("app.services.panel_accounts.assert_provision_modify", AsyncMock()),
        ):
            started = patch(target, value)
            started.start()
            self.addCleanup(started.stop)
        await self.open()
        async with self.sim.Session() as session:
            session.add_all([
                Plan(id=PLAN, name="ماهانه", price=PRICE, owner_reseller_id=SHOP, duration_days=30, data_limit_gb=10, pg_group_ids="1"),
                Plan(id=FOREIGN, name="دیگری", price=1, owner_reseller_id=OTHER, pg_group_ids="1"),
            ])
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == SHOP).values(pg_admin_username="shop41"))
            await session.commit()

    async def test_the_shops_sales_group_opens_it_and_a_receipt_becomes_an_account(self) -> None:
        await self.prepare()
        await self.tap("nv:res:home")
        self.assertNotIn("dep:n", self.data())
        await self.tap("nv:res:grp:sales")
        self.assertIn("dep:n", self.data())
        await self.tap("dep:n")
        await self.sim.type(PHOTO_ONLY)
        await self.tap("dep:z:0:0")
        self.assertIn(f"dep:q:0:0:{PLAN}", self.data())
        self.assertNotIn(f"dep:q:0:0:{FOREIGN}", self.data())
        await self.tap(f"dep:q:0:0:{PLAN}")
        screen, sell = self.last(), f"dep:Q:0:0:{PLAN}:{PRICE}"
        self.assertIn(sell, self.data())
        for _ in range(2):
            await self.sim._tap(screen, sell)
        (record,) = await self.records()
        self.assertEqual((record.amount, record.tracking_number, record.delivery_status), (PRICE, "778899", "delivered"))
        self.assertEqual(self.panel.calls.count("create"), 1)
        self.photo.assert_awaited_once()
        self.assertIn("/sub/token-of-", self.photo.await_args.args[2])
        self.assertEqual(self.photo.await_args.kwargs["username"], record.panel_username)

    async def test_an_account_is_renewed_by_its_name(self) -> None:
        await self.prepare()
        account = self.panel.add(70, "whatsapp_ali")
        self.panel.add(71, "foreign", owner="shop42")
        await self.write_receipt()
        await self.tap("dep:x:0")
        await self.sim.type("foreign")
        await self.sim.type("whatsapp_ali")
        self.assertIn("whatsapp_ali", self.last().text)
        await self.tap("dep:z:0:70")
        await self.tap(f"dep:q:0:70:{PLAN}")
        self.assertIn("فرق دارد", self.last().text)
        await self.tap(f"dep:Q:0:70:{PLAN}:250000")
        self.assertEqual(account["status"], "active")
        (record,) = await self.records()
        self.assertEqual((record.purpose, record.panel_user_id, record.amount), ("renew", 70, 250_000))
        await self.tap(f"dep:v:{record.id}")
        await self.tap(f"dep:w:{record.id}")
        self.assertEqual(self.photo.await_count, 2)

    async def test_a_used_receipt_offers_no_sale_and_a_forged_tap_sells_nothing(self) -> None:
        await self.prepare()
        await self.register()
        await self.write_receipt()
        self.assertNotIn("dep:z:0:0", self.data())
        await self.tap(f"dep:q:0:0:{PLAN}")
        await self.tap(f"dep:Q:0:0:{PLAN}:250000")
        await self.tap(f"dep:Q:0:0:{FOREIGN}:1")
        self.assertEqual((len(await self.records()), self.panel.calls), (1, []))

    async def test_a_lost_answer_is_checked_from_the_record(self) -> None:
        await self.prepare()
        self.panel.fail, self.panel.is_late = {"create": TimeoutError()}, True
        await self.write_receipt()
        await self.tap(f"dep:q:0:0:{PLAN}")
        await self.tap(f"dep:Q:0:0:{PLAN}:250000")
        (record,) = await self.records()
        await self.tap(f"dep:v:{record.id}")
        self.assertIn(f"dep:K:{record.id}", self.data())
        await self.tap(f"dep:K:{record.id}")
        self.assertEqual((await self.records())[0].delivery_status, "delivered")
        self.assertEqual(self.panel.calls.count("create"), 1)

    async def test_a_registered_deposit_can_still_be_sold_from(self) -> None:
        await self.prepare()
        record_id = await self.register()
        await self.tap(f"dep:z:{record_id}:0")
        await self.tap(f"dep:q:{record_id}:0:{PLAN}")
        await self.tap(f"dep:Q:{record_id}:0:{PLAN}:250000")
        self.assertEqual([record.delivery_status for record in await self.records()], ["delivered"])

    async def test_without_the_panel_rights_nothing_is_sold(self) -> None:
        await self.prepare({"update": True})
        await self.write_receipt()
        for data in ("dep:z:0:0", f"dep:q:0:0:{PLAN}", f"dep:Q:0:0:{PLAN}:250000"):
            await self.tap(data)
        self.assertEqual((await self.records(), self.panel.calls), ([], []))

    async def test_the_owner_finds_it_under_sales_and_plans(self) -> None:
        await self.open_platform()
        await self.tap("nv:adm:home")
        self.assertNotIn("dep:n", self.data())
        await self.tap("nv:adm:plans")
        self.assertIn("dep:n", self.data())
