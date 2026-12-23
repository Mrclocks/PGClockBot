"""«فروش دستی» in the web panel: sell while writing the deposit down, or later from its page, inside one's own shop."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from app.api.deposit_pages import PAGE
from app.db.models import Plan, ResellerProfile
from tests.test_deposit_ledger import AMOUNT_PAID, OTHER, SHOP
from tests.test_deposit_pages import FORM, HOSTILE, LOOKER, OTHER_SHOP, SELLER, DepositPageCase
from tests.test_hand_sale import FakePanel

PLAN, OTHER_PLAN = 61, 62
LINK = "/sub/token-of-"


class HandSalePageTests(DepositPageCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakePanel()
        for target, value in (
            ("app.services.pasarguard.get_pg_for_reseller", AsyncMock(return_value=self.panel)),
            ("app.services.service_import.get_pg_for_reseller", AsyncMock(return_value=self.panel)),
            ("app.services.plan_user_create.assert_provision_create", AsyncMock()),
            ("app.services.panel_accounts.assert_provision_modify", AsyncMock()),
            ("app.services.service_import_assign.lookup_budget_left", lambda _shop: True),
        ):
            started = patch(target, value)
            started.start()
            self.addCleanup(started.stop)

    async def seed(self) -> None:
        async with self.Session() as session:
            session.add_all([
                ResellerProfile(user_id=SHOP, pg_admin_username="shop41"),
                Plan(id=PLAN, name=HOSTILE, price=AMOUNT_PAID, owner_reseller_id=SHOP, duration_days=30, pg_group_ids="1"),
                Plan(id=OTHER_PLAN, name="دیگری", price=1, owner_reseller_id=OTHER, pg_group_ids="1"),
            ])
            await session.commit()

    async def sell(self, staff: dict = SELLER, **changes: str):
        return await self.call(staff, "POST", PAGE, **(FORM | {"sale": "new", "plan_id": str(PLAN)} | changes))

    async def test_the_form_sells_once_and_its_page_shows_the_link(self) -> None:
        await self.seed()
        page = (await self.call(SELLER, "GET", f"{PAGE}/new")).text
        self.assertIn(f'value="{PLAN}"', page)
        self.assertNotIn(f'value="{OTHER_PLAN}"', page)
        self.assertNotIn(HOSTILE, page)
        first, second = await self.sell(), await self.sell()
        self.assertEqual((first.status_code, first.headers["location"]), (303, second.headers["location"]))
        self.assertEqual((await self.records(), self.panel.calls.count("create")), (1, 1))
        where = first.headers["location"]
        self.assertIn(LINK, (await self.call(SELLER, "GET", where)).text)
        looked = await self.call(LOOKER, "GET", where)
        self.assertEqual(looked.status_code, 200)
        self.assertNotIn(LINK, looked.text)
        self.assertEqual((await self.call(OTHER_SHOP, "GET", where)).status_code, 404)

    async def test_a_silent_panel_does_not_break_the_page(self) -> None:
        await self.seed()
        where = (await self.sell()).headers["location"]
        self.panel.fail = {"by_id": TimeoutError()}
        page = await self.call(SELLER, "GET", where)
        self.assertEqual(page.status_code, 200)
        self.assertIn("از پنل خوانده نشد", page.text)

    async def test_wrong_choices_write_and_sell_nothing(self) -> None:
        await self.seed()
        self.panel.add(71, "foreign", owner="shop42")
        for changes in ({"plan_id": ""}, {"plan_id": str(OTHER_PLAN)}, {"sale": "renew", "account": "foreign"},
                        {"sale": "renew", "account_id": "71"}):
            with self.subTest(changes=changes):
                self.assertEqual((await self.sell(**changes)).status_code, 400)
        self.assertEqual((await self.sell(LOOKER)).status_code, 400)
        self.assertEqual(await self.records(), 0)
        self.assertFalse({"create", "modify"} & set(self.panel.calls))

    async def test_an_account_is_checked_then_renewed(self) -> None:
        await self.seed()
        account = self.panel.add(70, "ali_1")
        self.panel.add(71, "foreign", owner="shop42")
        path = f"{PAGE}/account"
        self.assertIn('name="account_id" value="70"', (await self.call(SELLER, "POST", path, account="ali_1")).text)
        for staff, name in ((SELLER, "foreign"), (SELLER, HOSTILE), (LOOKER, "ali_1"), (OTHER_SHOP, "ali_1")):
            with self.subTest(name=name, shop=staff["bot_user_id"]):
                answer = await self.call(staff, "POST", path, account=name)
                self.assertNotIn("account_id", answer.text)
                self.assertNotIn(HOSTILE, answer.text)
        self.assertEqual((await self.sell(sale="renew", account="ali_1", account_id="70")).status_code, 303)
        self.assertEqual(account["status"], "active")

    async def test_a_lost_answer_is_checked_from_the_page(self) -> None:
        await self.seed()
        self.panel.fail, self.panel.is_late = {"create": TimeoutError("secret")}, True
        where = (await self.sell()).headers["location"]
        page = (await self.call(SELLER, "GET", where)).text
        self.assertIn(f'action="{where}/check"', page)
        self.assertNotIn("secret", page)
        for staff in (LOOKER, OTHER_SHOP):
            self.assertIn((await self.call(staff, "POST", f"{where}/check", x="1")).status_code, (400, 404))
        done = await self.call(SELLER, "POST", f"{where}/check", x="1")
        self.assertEqual(done.headers["location"], f"{where}?ok=delivered")
        self.assertEqual(self.panel.calls.count("create"), 1)

    async def test_a_written_deposit_is_sold_from_later_and_only_by_its_shop(self) -> None:
        await self.seed()
        record_id = await self.register(sale="none")
        where, form = f"{PAGE}/{record_id}", {"sale": "new", "plan_id": str(PLAN)}
        self.assertIn(f'action="{where}/sell"', (await self.call(SELLER, "GET", where)).text)
        self.assertEqual((await self.call(OTHER_SHOP, "POST", f"{where}/sell", **form)).status_code, 404)
        self.assertEqual((await self.call(LOOKER, "POST", f"{where}/sell", **form)).status_code, 400)
        self.assertEqual((await self.call(SELLER, "POST", f"{where}/sell", **form)).status_code, 303)
        self.assertEqual((await self.call(SELLER, "POST", f"{where}/sell", **form)).status_code, 400)
        self.assertEqual(self.panel.calls.count("create"), 1)
        self.assertEqual((await self.record(record_id)).delivery_status, "delivered")
