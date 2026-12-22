"""Customer trust in the bots: who sees it, who changes it, one shop's customers only, and each change once.

The taps go through the real dispatcher, so permissions, the reason prompt and saving run unchanged.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import select

from app.db.models import BotUser, CustomerTrustEvent, Payment, ShopStaffAction
from app.services import bot_feedback_texts as feedback
from app.services import customer_trust as trust
from app.services.shop_customer_block import shop_block_state
from app.services.trust_settings import AUTO_BLOCK_KEY
from app.services.users import set_setting
from tests.chat_sim import ChatSim

STAFF_TG = 7710
SHOP, OTHER, BUYER, STRANGER = 900, 901, 7, 8
HOSTILE = "<b>Eve</b>"
VIEW, CHANGE = "dashboard,users,payments", "dashboard,users,payments,trust_adjust"


class TrustBotCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(STAFF_TG)
        self.addAsyncCleanup(self.sim.stop)

    async def seed(self, shop: int | None) -> None:
        async with self.sim.Session() as session:
            if shop is None:
                session.add(BotUser(id=SHOP, telegram_id=9900, referral_code="s", role="reseller"))
            session.add(BotUser(id=OTHER, telegram_id=9901, referral_code="o", role="reseller"))
            await session.flush()
            session.add_all([
                BotUser(id=BUYER, telegram_id=9007, referral_code="b", full_name=HOSTILE, reseller_id=shop),
                BotUser(id=STRANGER, telegram_id=9008, referral_code="c", full_name="غریبه", reseller_id=OTHER),
            ])
            await session.flush()
            session.add_all([
                Payment(id=payment, user_id=user, amount=10, method="card", status="rejected", is_wallet_topup=True,
                        wallet_shop_id=owner, receipt_file_id="photo")
                for payment, user, owner in ((5, BUYER, shop), (6, STRANGER, OTHER), (9, BUYER, shop))
            ])
            await session.flush()
            session.add_all([
                CustomerTrustEvent(id=1, user_id=BUYER, shop_id=shop, kind="reject", delta=-15, title="مبلغ کم", actor="a", payment_id=5),
                CustomerTrustEvent(id=2, user_id=STRANGER, shop_id=OTHER, kind="reject", delta=-15, title="t", actor="a", payment_id=6),
            ])
            await session.commit()

    async def open_shop(self, permissions: str = CHANGE) -> None:
        await self.sim.start_shop(staff=True)
        await self.sim.grant_shop(permissions)
        await self.seed(SHOP)
        await self.sim.type("/start")

    async def open_platform(self) -> None:
        await self.sim.start(owner=True)
        await self.seed(None)
        await self.sim.type("/start")

    def last(self):
        return [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]

    def data(self) -> list[str]:
        return [data for row in self.last().inline for _text, data in row]

    async def tap(self, data: str) -> None:
        await self.sim._tap(self.last(), data)

    async def change(self, data: str, reason: str = "دلیل روشن") -> None:
        await self.tap(data)
        await self.sim.type(reason)
        await self.sim.tap("✅ ادامه")

    async def score(self, user: int = BUYER, shop: int | None = SHOP) -> int:
        async with self.sim.Session() as session:
            return (await trust.trust_of(session, shop, user)).score

    async def events(self) -> list[CustomerTrustEvent]:
        async with self.sim.Session() as session:
            return list(await session.scalars(select(CustomerTrustEvent).order_by(CustomerTrustEvent.id)))


class ShopTrustTests(TrustBotCase):
    async def test_the_list_opens_from_the_customers_group_and_shows_this_shop_only(self) -> None:
        await self.open_shop()
        await self.tap("nv:res:grp:customers")
        self.assertIn("trs:l:all:1", self.data())
        await self.tap("trs:l:all:1")
        self.assertIn(f"trs:v:{BUYER}", self.data())
        self.assertNotIn(f"trs:v:{STRANGER}", self.data())
        await self.tap("trs:l:risky:1")
        self.assertNotIn(f"trs:v:{BUYER}", self.data())

    async def test_the_customer_card_opens_the_trust_screen_escaped(self) -> None:
        await self.open_shop()
        await self.tap(f"res:user:{BUYER}")
        self.assertIn(f"trs:v:{BUYER}", self.data())
        await self.tap(f"trs:v:{BUYER}")
        self.assertNotIn(HOSTILE, self.last().text)
        self.assertIn("&lt;b&gt;Eve", self.last().text)
        self.assertIn("۵۵", self.last().text)

    async def test_a_change_asks_for_a_reason_and_is_logged(self) -> None:
        await self.open_shop()
        await self.tap(f"trs:v:{BUYER}")
        await self.tap(f"trs:a:{BUYER}")
        await self.tap(f"trs:A:{BUYER}:-20")
        self.assertEqual(await self.score(), 55)
        await self.sim.type("دلیل روشن")
        await self.sim.tap("✅ ادامه")
        self.assertEqual(await self.score(), 35)
        self.assertEqual((await self.events())[-1].note, "دلیل روشن")
        async with self.sim.Session() as session:
            logged = (await session.scalars(select(ShopStaffAction))).all()
        self.assertEqual([(row.action, row.shop_id) for row in logged], [("trust_adjust", SHOP)])

    async def test_a_second_tap_on_continue_changes_nothing_more(self) -> None:
        await self.open_shop()
        await self.tap(f"trs:A:{BUYER}:-20")
        await self.sim.type("دلیل روشن")
        prompt = self.last()
        for _ in range(2):
            await self.sim._tap(prompt, f"trs:A:{BUYER}:-20")
        self.assertEqual(await self.score(), 35)

    async def test_undoing_an_event_gives_the_points_back_once(self) -> None:
        await self.open_shop()
        await self.tap(f"trs:g:{BUYER}:1")
        self.assertIn(f"trs:R:{BUYER}:1", self.data())
        await self.change(f"trs:R:{BUYER}:1")
        self.assertEqual(await self.score(), 70)
        await self.change(f"trs:R:{BUYER}:1")
        self.assertIn(trust.EVENT_GONE, self.sim.telegram.alerts)
        self.assertEqual(await self.score(), 70)

    async def test_a_second_fake_receipt_blocks_when_the_shop_asked_for_it(self) -> None:
        await self.open_shop()
        async with self.sim.Session() as session:
            await set_setting(session, AUTO_BLOCK_KEY, "1", reseller_id=SHOP)
            await session.commit()
        await self.change(f"trs:F:{BUYER}:5", "فیش ساختگی")
        await self.change(f"trs:F:{BUYER}:9", "فیش ساختگی")
        fakes = [event for event in await self.events() if event.kind == trust.KIND_FAKE]
        self.assertEqual([(event.payment_id, event.note) for event in fakes], [(5, "فیش ساختگی"), (9, "فیش ساختگی")])
        async with self.sim.Session() as session:
            self.assertTrue((await shop_block_state(session, BUYER, SHOP))[0])
            self.assertFalse((await session.get(BotUser, BUYER)).is_blocked)

    async def test_another_shops_customer_events_and_payments_are_out_of_reach(self) -> None:
        await self.open_shop()
        before = len(await self.events())
        await self.tap(f"trs:v:{STRANGER}")
        await self.tap(f"trs:g:{BUYER}:2")
        self.assertIn(trust.NOT_FOUND, self.sim.telegram.alerts)
        self.assertIn(trust.EVENT_GONE, self.sim.telegram.alerts)
        for data in (f"trs:A:{STRANGER}:-20", f"trs:R:{STRANGER}:2", f"trs:R:{BUYER}:2", f"trs:F:{STRANGER}:6",
                     f"trs:F:{BUYER}:6"):
            with self.subTest(data=data):
                await self.change(data)
        self.assertEqual(await self.score(STRANGER, OTHER), 55)
        self.assertEqual(len(await self.events()), before)

    async def test_viewing_needs_payments_and_changing_needs_its_own_permission(self) -> None:
        await self.open_shop(VIEW)
        await self.tap(f"trs:v:{BUYER}")
        self.assertNotIn(f"trs:a:{BUYER}", self.data())
        for data in (f"trs:a:{BUYER}", f"trs:A:{BUYER}:-20", f"trs:R:{BUYER}:1", f"trs:F:{BUYER}:5"):
            with self.subTest(data=data):
                self.sim.telegram.alerts.clear()
                await self.tap(data)
                self.assertEqual(self.sim.telegram.alerts, [feedback.NO_ACCESS])
        self.assertEqual(await self.score(), 55)

    async def test_without_the_payments_permission_there_is_no_door(self) -> None:
        await self.open_shop("dashboard,users,trust_adjust")
        await self.tap(f"res:user:{BUYER}")
        self.assertNotIn(f"trs:v:{BUYER}", self.data())
        for data in ("trs:l:all:1", f"trs:v:{BUYER}", f"trs:A:{BUYER}:-20"):
            self.sim.telegram.alerts.clear()
            await self.tap(data)
            self.assertEqual(self.sim.telegram.alerts, [feedback.NO_ACCESS])

    async def test_ids_and_points_out_of_range_change_nothing(self) -> None:
        await self.open_shop()
        await self.tap("trs:v:9999999999")
        self.assertIn(trust.NOT_FOUND, self.sim.telegram.alerts)
        for data in (f"trs:A:{BUYER}:-31", f"trs:A:{BUYER}:0", f"trs:F:{BUYER}:9999999999"):
            await self.change(data)
        self.assertEqual(await self.score(), 55)


class PlatformTrustTests(TrustBotCase):
    async def test_the_owner_manages_platform_customers_from_the_users_hub_and_the_card(self) -> None:
        await self.open_platform()
        await self.tap("nv:adm:users")
        self.assertIn("trs:l:all:1", self.data())
        await self.tap("trs:l:all:1")
        self.assertIn(f"trs:v:{BUYER}", self.data())
        self.assertNotIn(f"trs:v:{STRANGER}", self.data())
        await self.tap(f"adm:users:view:{BUYER}")
        self.assertIn(f"trs:v:{BUYER}", self.data())
        await self.change(f"trs:A:{BUYER}:10")
        self.assertEqual(await self.score(shop=None), 65)
        self.assertEqual(await self.score(STRANGER, OTHER), 55)


if __name__ == "__main__":
    unittest.main()
