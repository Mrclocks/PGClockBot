"""Tapping a hub queue badge opens a list whose total is the badge and that reaches every item."""

from __future__ import annotations

import re
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app.db.models import BotUser, Payment, ServiceCancellation, Ticket, UserService
from app.services.numbers import to_fa_digits
from tests.chat_sim import ChatSim, Shown

ADMIN_PANEL = "🛠 پنل ادمین"
RECEIPTS = 23
TICKETS = 13
CLOSED_CANCELLATIONS = 45


def _buttons(shown: Shown) -> list[tuple[str, str]]:
    return [button for row in shown.inline for button in row]


class _Platform(unittest.IsolatedAsyncioTestCase):
    owner = True

    async def asyncSetUp(self) -> None:
        self.sim = ChatSim(5001 if self.owner else 6001)
        await self.sim.start(owner=self.owner)
        self.addAsyncCleanup(self.sim.stop)
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        async with self.sim.Session() as session:
            session.add_all([
                BotUser(id=50, telegram_id=6495996073, referral_code="u1", full_name="Customer <b>x</b>"),
                BotUser(id=51, telegram_id=7000000001, referral_code="r1", full_name="Shop", role="reseller"),
            ])
            await session.flush()
            session.add_all([
                Payment(id=100 + n, user_id=50, amount=1000, receipt_file_id=f"r{n}", is_wallet_topup=True)
                for n in range(RECEIPTS)
            ])
            session.add(Payment(id=200, user_id=50, amount=1000, receipt_file_id="shop",
                                is_wallet_topup=True, wallet_shop_id=51))
            session.add_all([Ticket(id=300 + n, user_id=50, subject=f"t{n}", status="open") for n in range(TICKETS)])
            session.add(Ticket(id=350, user_id=50, subject="answered", status="answered"))
            session.add(UserService(id=1, bot_user_id=50, pg_username="u1", pg_user_id=1))
            await session.flush()
            session.add(ServiceCancellation(id=1, service_id=1, user_id=50, reason="old", pg_user_id=1,
                                            status="pending"))
            session.add_all([
                ServiceCancellation(id=2 + n, service_id=1, user_id=50, reason="done", pg_user_id=1,
                                    status="rejected")
                for n in range(CLOSED_CANCELLATIONS)
            ])
            await session.commit()

    def newest(self) -> Shown:
        return self.sim.telegram.visible()[-1]

    async def open_badge(self, label: str) -> Shown:
        await self.sim.type(ADMIN_PANEL)
        hub = self.newest()
        badge = next((text, data) for text, data in _buttons(hub) if text.startswith(label))
        await self.sim._tap(hub, badge[1])
        return badge[0], self.newest()

    async def walk(self, first: Shown, item: re.Pattern[str]) -> list[str]:
        """Every item button, page after page, following «بعدی» like a person would."""
        seen: list[str] = []
        screen = first
        while True:
            seen += [data for text, data in _buttons(screen) if item.match(data)]
            following = next((data for text, data in _buttons(screen) if "بعدی" in text), None)
            if following is None:
                return seen
            await self.sim._tap(screen, following)
            screen = self.newest()


class PlatformQueueTests(_Platform):
    async def test_the_receipt_badge_and_its_list_agree_and_every_receipt_is_reachable(self) -> None:
        label, listed = await self.open_badge("🧾 رسید")
        self.assertEqual(label, f"🧾 رسید ({to_fa_digits(RECEIPTS)})")
        self.assertIn(f"رسیدهای در انتظار بررسی: {to_fa_digits(RECEIPTS)}", listed.text)
        self.assertNotIn("<b>x</b>", listed.text)
        opened = await self.walk(listed, re.compile(r"^oq:p:rv:\d+$"))
        self.assertEqual(sorted(opened), sorted(f"oq:p:rv:{100 + n}" for n in range(RECEIPTS)))

    async def test_opening_a_receipt_sends_it_with_approve_and_reject(self) -> None:
        _label, listed = await self.open_badge("🧾 رسید")
        await self.sim._tap(listed, "oq:p:rv:105")
        card = self.newest()
        self.assertTrue(card.text.startswith("رسید #105"), self.sim.screen())
        self.assertEqual([data for _text, data in _buttons(card)], ["payrev:ok:105", "payrev:no:105"])

    async def test_a_reviewed_or_foreign_receipt_is_not_sent(self) -> None:
        _label, listed = await self.open_badge("🧾 رسید")
        async with self.sim.Session() as session:
            (await session.get(Payment, 101)).status = "rejected"
            await session.commit()
        before = len(self.sim.telegram.visible())
        for data in ("oq:p:rv:101", "oq:p:rv:200", "oq:p:rv:9999999999"):
            await self.sim._tap(listed, data)
        self.assertEqual(len(self.sim.telegram.visible()), before, self.sim.screen())
        self.assertNotIn("payrev:ok:200", [d for m in self.sim.telegram.visible() for _t, d in _buttons(m)])

    async def test_the_ticket_badge_lists_exactly_the_waiting_tickets(self) -> None:
        label, listed = await self.open_badge("🎫 تیکت")
        self.assertEqual(label, f"🎫 تیکت ({to_fa_digits(TICKETS)})")
        self.assertIn(f"تیکت‌های در انتظار پاسخ: {to_fa_digits(TICKETS)}", listed.text)
        opened = await self.walk(listed, re.compile(r"^tkv:o:\d+:0$"))
        self.assertEqual(sorted(opened), sorted(f"tkv:o:{300 + n}:0" for n in range(TICKETS)))
        # The waiting/answered tabs sit inside the rich message, each with its count.
        self.assertIn(f"💬 پاسخ‌داده‌شده ({to_fa_digits(1)})", self.newest().text)
        self.assertIn("oq:p:t:a:0", self.newest().text)
        await self.sim._tap(self.newest(), "oq:p:t:a:0")
        self.assertIn("tkv:o:350:0", [data for _text, data in _buttons(self.newest())])
        self.assertIn(f"🎫 در انتظار پاسخ ({to_fa_digits(TICKETS)})", self.newest().text)

    async def test_an_old_open_cancellation_behind_newer_closed_ones_is_listed(self) -> None:
        label, listed = await self.open_badge("📝 لغو")
        self.assertEqual(label, "📝 لغو (۱)")
        self.assertIn("adm:cancel:view:1", [data for _text, data in _buttons(listed)])


class NonOwnerQueueTests(_Platform):
    owner = False

    async def test_a_customer_cannot_open_the_platform_queues(self) -> None:
        await self.sim.type("/start")
        screen = self.newest()
        before = len(self.sim.telegram.visible())
        for data in ("oq:p:r:0", "oq:p:t:w:0", "oq:p:c:0", "oq:p:rv:100", "oq:s:r:0"):
            await self.sim._tap(screen, data)
        self.assertEqual(len(self.sim.telegram.visible()), before, self.sim.screen())
        self.assertNotIn("payrev:ok:100", [d for m in self.sim.telegram.visible() for _t, d in _buttons(m)])


class ShopQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sim = ChatSim(7001)
        await self.sim.start_shop(staff=True)
        self.addAsyncCleanup(self.sim.stop)
        for target, value in (
            ("app.bot.middlewares._rate_limited", MagicMock(return_value=False)),
            ("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.sim.Session() as session:
            session.add(BotUser(id=60, telegram_id=8000000001, referral_code="c1", full_name="Buyer"))
            await session.flush()
            session.add_all([
                Payment(id=400, user_id=60, amount=1000, receipt_file_id="own", is_wallet_topup=True,
                        wallet_shop_id=900),
                Payment(id=401, user_id=60, amount=1000, receipt_file_id="platform", is_wallet_topup=True),
            ])
            await session.commit()

    async def test_a_shop_lists_and_opens_only_its_own_receipts(self) -> None:
        await self.sim.type("/start")
        screen = self.sim.telegram.visible()[-1]
        await self.sim._tap(screen, "oq:s:r:0")
        listed = self.sim.telegram.visible()[-1]
        self.assertIn("رسیدهای در انتظار بررسی: ۱", listed.text, self.sim.screen())
        self.assertEqual([d for _t, d in _buttons(listed) if d.startswith("oq:s:rv:")], ["oq:s:rv:400"])
        await self.sim._tap(listed, "oq:s:rv:401")
        await self.sim._tap(listed, "oq:p:r:0")
        shown = [d for m in self.sim.telegram.visible() for _t, d in _buttons(m)]
        self.assertNotIn("payrev:ok:401", shown)
        self.assertNotIn("oq:p:rv:401", shown)


if __name__ == "__main__":
    unittest.main()
