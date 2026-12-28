"""An account sold by hand: one deposit gives one panel account or one renewal, also when the panel's answer is lost."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import DepositRecord, Plan, ResellerProfile, ShopStaffAction, UserService
from app.services import deposit_ledger as ledger
from app.services import hand_sale
from app.services.deposit_delivery import CHECK, DELIVERED
from app.services.deposit_matching import DepositEvidence
from app.services.hand_sale import AccountSale, SaleNotDelivered
from app.services.panel_accounts import NOT_YOURS, OTHER_SHOP, find_account, read_lookup
from app.services.pasarguard import PasarGuardError
from tests.test_deposit_ledger import ACTOR, AMOUNT_PAID, BUYER, OTHER, SHOP, STRANGER, DepositCase, key

RIGHTS = {"create": True, "update": True, "reset_usage": True}
STAFF = {"role": "reseller", "permissions": ["deposits", "customer_services"], "bot_user_id": SHOP, "pg_user_actions": RIGHTS}
GB = 1024**3
PLAN, OTHER_PLAN, TRIAL = 1, 2, 3


class FakePanel:
    """The panel calls of a sale; ``fail`` runs in place of the answer, after the write when ``is_late``."""

    _login_username = "shop41"

    def __init__(self) -> None:
        self.users: dict[int, dict[str, Any]] = {}
        self.calls: list[str] = []
        self.fail: dict[str, Exception] = {}
        self.is_late = False

    def add(self, user_id: int, username: str, *, owner: str = "shop41", used: int = 0, note: str = "") -> dict[str, Any]:
        self.users[user_id] = {
            "id": user_id, "username": username, "admin": {"username": owner}, "used_traffic": used, "data_limit": GB,
            "status": "expired", "expire": "2026-01-01T00:00:00Z", "note": note,
            "subscription_url": f"https://panel.example/sub/token-of-{username}",
        }
        return self.users[user_id]

    def _call(self, name: str, write: Any = None) -> Any:
        self.calls.append(name)
        error = self.fail.get(name)
        if error is not None and not self.is_late:
            raise error
        answer = write() if write else None
        if error is not None:
            raise error
        return answer

    async def create_user(self, payload: dict[str, Any]) -> dict[str, Any]:
        def write() -> dict[str, Any]:
            if any(user["username"] == payload["username"] for user in self.users.values()):
                raise PasarGuardError("exists", status_code=409)
            return self.add(900 + len(self.users), payload["username"], note=payload["note"])

        return self._call("create", write)

    async def get_user_by_username(self, username: str) -> dict[str, Any]:
        self._call("by_name")
        return self._found(user for user in self.users.values() if user["username"] == username)

    async def get_user_by_id(self, user_id: int, *, use_cache: bool = True) -> dict[str, Any]:
        self._call("by_id")
        return self._found(user for user in self.users.values() if user["id"] == user_id)

    @staticmethod
    def _found(users: Any) -> dict[str, Any]:
        user = next(users, None)
        if user is None:
            raise PasarGuardError("missing", status_code=404)
        return user

    async def reset_user_by_id(self, user_id: int) -> None:
        self._call("reset", lambda: self.users[user_id].update(used_traffic=0))

    async def modify_user_by_id(self, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self._call("modify", lambda: self.users[user_id].update(payload))
        return self.users[user_id]


class HandSaleCase(DepositCase):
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
        await self.make_customers()
        async with self.Session() as session:
            session.add_all([
                ResellerProfile(user_id=SHOP, pg_admin_username="shop41"),
                Plan(id=PLAN, name="ماهانه", price=250_000, owner_reseller_id=SHOP, duration_days=30, data_limit_gb=50, pg_group_ids="1"),
                Plan(id=OTHER_PLAN, name="دیگری", price=1, owner_reseller_id=OTHER, pg_group_ids="1"),
                Plan(id=TRIAL, name="تست", price=0, owner_reseller_id=SHOP, is_trial=True, pg_group_ids="1"),
            ])
            await session.commit()

    async def sell(self, sale: AccountSale = AccountSale(PLAN), *, request: str = "a", tracking: str = "123456", staff: dict = STAFF) -> int:
        deposit = ledger.ManualDeposit(DepositEvidence(amount=AMOUNT_PAID, tracking_number=tracking), "other")
        async with self.Session() as session:
            return (await hand_sale.sell(session, staff, SHOP, deposit, sale, actor=ACTOR, request_key=key(request))).record_id

    async def again(self, record_id: int, sale: AccountSale = AccountSale(PLAN)) -> None:
        async with self.Session() as session:
            await hand_sale.deliver_sale(session, STAFF, SHOP, record_id, sale, actor=ACTOR)

    async def check(self, record_id: int, shop: int = SHOP) -> bool:
        async with self.Session() as session:
            return await hand_sale.check_sale(session, STAFF, shop, record_id, actor=ACTOR)

    async def only(self) -> DepositRecord:
        (record,) = await self.records()
        return record


class NewAccountTests(HandSaleCase):
    async def test_a_sale_writes_the_deposit_and_makes_one_account(self) -> None:
        record_id = await self.sell()
        self.assertEqual(await self.sell(), record_id)
        self.assertEqual(self.panel.calls.count("create"), 1)
        record = await self.only()
        self.assertEqual((record.delivery_status, record.purpose, record.plan_name), (DELIVERED, "new", "ماهانه"))
        account = self.panel.users[record.panel_user_id]
        self.assertEqual(account["username"], record.panel_username)
        async with self.Session() as session:
            self.assertIn("/sub/token-of-", await hand_sale.sale_link(session, STAFF, SHOP, record))
            looker = STAFF | {"permissions": ["deposits"], "pg_user_actions": {}}
            self.assertIsNone(await hand_sale.sale_link(session, looker, SHOP, record))
            actions = list(await session.scalars(select(ShopStaffAction.action)))
        self.assertEqual(sorted(actions), ["deposit_deliver", "deposit_register"])

    async def test_two_taps_at_once_make_one_account(self) -> None:
        await asyncio.gather(self.sell(), self.sell(), return_exceptions=True)
        self.assertEqual(self.panel.calls.count("create"), 1)
        self.assertEqual((await self.only()).delivery_status, DELIVERED)

    async def test_a_used_deposit_sells_nothing(self) -> None:
        await self.sell()
        with self.assertRaises(ledger.DepositAlreadyUsed):
            await self.sell(request="b")
        self.assertEqual(self.panel.calls.count("create"), 1)

    async def test_a_lost_answer_is_closed_with_the_account_it_made(self) -> None:
        self.panel.fail, self.panel.is_late = {"create": TimeoutError("secret")}, True
        with self.assertRaises(SaleNotDelivered) as lost:
            await self.sell()
        self.assertNotIn("secret", str(lost.exception))
        record_id = lost.exception.record_id
        self.assertEqual((await self.only()).delivery_status, CHECK)
        with self.assertRaises(ledger.DepositError):
            await self.again(record_id)
        self.assertTrue(await self.check(record_id))
        record = await self.only()
        self.assertEqual((record.delivery_status, record.panel_user_id), (DELIVERED, 900))
        self.assertEqual(self.panel.calls.count("create"), 1)

    async def test_a_request_that_never_arrived_is_tried_again_under_the_same_name(self) -> None:
        self.panel.fail = {"create": TimeoutError()}
        with self.assertRaises(SaleNotDelivered):
            await self.sell()
        name = (await self.only()).panel_username
        record_id = (await self.only()).id
        self.assertFalse(await self.check(record_id))
        self.panel.fail = {}
        await self.again(record_id)
        self.assertEqual([user["username"] for user in self.panel.users.values()], [name])

    async def test_an_account_that_arrives_after_the_check_is_not_made_twice(self) -> None:
        self.panel.fail = {"create": TimeoutError()}
        with self.assertRaises(SaleNotDelivered):
            await self.sell()
        record = await self.only()
        await self.check(record.id)
        self.panel.fail = {}
        self.panel.add(950, record.panel_username, note=f"{hand_sale.sale_note(record.id)} by x")
        with self.assertRaises(ledger.DepositError):
            await self.again(record.id)
        self.assertTrue(await self.check(record.id))
        self.assertEqual(len(self.panel.users), 1)

    async def test_somebody_elses_account_with_the_name_is_never_taken(self) -> None:
        self.panel.fail = {"create": TimeoutError()}
        with self.assertRaises(SaleNotDelivered):
            await self.sell()
        record = await self.only()
        self.panel.add(950, record.panel_username, note=f"{hand_sale.sale_note(record.id)}7 by x")
        self.assertFalse(await self.check(record.id))
        self.panel.fail = {}
        await self.again(record.id)
        self.assertNotEqual((await self.only()).panel_username, record.panel_username)

    async def test_a_clear_refusal_opens_the_deposit_again(self) -> None:
        self.panel.fail = {"create": PasarGuardError("bad", status_code=422)}
        with self.assertRaises(SaleNotDelivered) as refused:
            await self.sell()
        self.assertIsNone((await self.only()).delivery_status)
        self.panel.fail = {}
        await self.again(refused.exception.record_id)
        self.assertEqual((await self.only()).delivery_status, DELIVERED)

    async def test_a_plan_or_right_that_is_not_theirs_writes_nothing(self) -> None:
        for sale, staff in ((AccountSale(OTHER_PLAN), STAFF), (AccountSale(TRIAL), STAFF),
                            (AccountSale(PLAN), STAFF | {"pg_user_actions": {"update": True}})):
            with self.subTest(sale=sale), self.assertRaises(ValueError):
                await self.sell(sale, staff=staff)
        self.assertEqual((await self.records(), self.panel.calls), ([], []))


class RenewalTests(HandSaleCase):
    async def test_an_account_without_a_customer_gets_a_fresh_period(self) -> None:
        account = self.panel.add(70, "whatsapp_ali", used=GB)
        await self.sell(AccountSale(PLAN, 70))
        self.assertEqual((account["used_traffic"], account["data_limit"], account["status"]), (GB, 51 * GB, "active"))
        self.assertNotIn("reset", self.panel.calls)
        end = datetime.fromisoformat(account["expire"].replace("Z", "+00:00"))
        self.assertAlmostEqual((end - datetime.now(timezone.utc)) / timedelta(days=1), 30, places=1)
        record = await self.only()
        self.assertEqual((record.purpose, record.panel_username, record.delivery_status), ("renew", "whatsapp_ali", DELIVERED))

    async def test_a_lost_renewal_is_proved_by_its_end_date(self) -> None:
        self.panel.add(70, "ali_1")
        for is_late in (True, False):
            with self.subTest(is_late=is_late):
                self.panel.fail, self.panel.is_late = {"modify": TimeoutError()}, is_late
                self.panel.users[70]["expire"] = "2026-01-01T00:00:00Z"
                with self.assertRaises(SaleNotDelivered) as lost:
                    await self.sell(AccountSale(PLAN, 70), request="ab"[is_late], tracking=f"55555{int(is_late)}")
                self.panel.fail = {}
                self.assertEqual(await self.check(lost.exception.record_id), is_late)

    async def test_a_bot_customers_account_is_renewed_as_their_service(self) -> None:
        self.panel.add(70, "ali_1")
        async with self.Session() as session:
            session.add(UserService(id=11, bot_user_id=BUYER, pg_username="ali_1", pg_user_id=70, shop_id=SHOP, subscription_token="t"))
            await session.commit()
        with patch("app.services.deposit_delivery.admin_renew_service", AsyncMock()) as renew, \
                patch("app.services.deposit_delivery.notify_customers", AsyncMock()) as notify:
            await self.sell(AccountSale(PLAN, 70))
        renew.assert_awaited_once()
        notify.assert_awaited_once()
        self.assertNotIn("modify", self.panel.calls)
        record = await self.only()
        self.assertEqual((record.service_id, record.panel_user_id), (11, 70))

    async def test_another_shops_account_is_neither_shown_nor_renewed(self) -> None:
        self.panel.add(70, "foreign", owner="shop42")
        self.panel.add(71, "attached")
        async with self.Session() as session:
            session.add(UserService(bot_user_id=STRANGER, pg_username="attached", pg_user_id=71, shop_id=OTHER))
            await session.commit()
        for name, user_id, text in (("foreign", 70, NOT_YOURS), ("attached", 71, OTHER_SHOP), ("nobody", 72, None)):
            with self.subTest(name=name):
                async with self.Session() as session:
                    with self.assertRaises(ValueError) as refused:
                        await find_account(session, SHOP, read_lookup(name))
                self.assertEqual(str(refused.exception), text or NOT_YOURS)
                with self.assertRaises(ValueError):
                    await self.sell(AccountSale(PLAN, user_id))
        self.assertEqual(await self.records(), [])
        self.assertNotIn("modify", self.panel.calls)

    async def test_a_renewal_needs_no_right_to_reset_usage(self) -> None:
        account = self.panel.add(70, "ali_1", used=5 * GB)
        await self.sell(AccountSale(PLAN, 70), staff=STAFF | {"pg_user_actions": {"create": True, "update": True}})
        self.assertEqual((account["used_traffic"], account["data_limit"]), (5 * GB, 55 * GB))

    async def test_an_account_the_panel_resets_by_itself_is_reset_and_gets_the_plain_volume(self) -> None:
        account = self.panel.add(70, "ali_1", used=5 * GB)
        account["data_limit_reset_strategy"] = "month"
        await self.sell(AccountSale(PLAN, 70))
        self.assertEqual((account["used_traffic"], account["data_limit"]), (0, 50 * GB))

    async def test_a_periodic_account_needs_the_right_to_reset_it(self) -> None:
        self.panel.add(70, "ali_1", used=5)["data_limit_reset_strategy"] = "month"
        staff = STAFF | {"pg_user_actions": {"create": True, "update": True}}
        with self.assertRaises(SaleNotDelivered):
            await self.sell(AccountSale(PLAN, 70), staff=staff)
        self.assertNotIn("modify", self.panel.calls)
        self.assertIsNone((await self.only()).delivery_status)

    async def test_a_silent_panel_proves_nothing(self) -> None:
        self.panel.add(70, "ali_1")
        self.panel.fail = {"modify": TimeoutError()}
        with self.assertRaises(SaleNotDelivered) as lost:
            await self.sell(AccountSale(PLAN, 70))
        self.panel.fail = {"by_id": TimeoutError()}
        with self.assertRaises(ValueError):
            await self.check(lost.exception.record_id)
        with self.assertRaises(ledger.DepositError):
            await self.check(lost.exception.record_id, shop=OTHER)
        self.assertEqual((await self.only()).delivery_status, CHECK)
