"""Renewal offers the service's own plan first, then its own category, like the shop."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import func, select, update

from app.bot.panel_history import panel_history
from app.db.models import BotUser, Order, Plan, PlanCategory, UserService
from app.services.renewal_category import renewal_unavailable_text
from app.services.service_renewals import renewal_choices
from tests.chat_sim import ChatSim
from tests.postgres_support import add_rows

BACK = "بازگشت"


def _plan(plan_id: int, category_id: int | None, *, gb: float = 50, days: int = 30) -> SimpleNamespace:
    return SimpleNamespace(id=plan_id, category_id=category_id, data_limit_gb=gb, duration_days=days)



# A used-up service (expired, unlimited volume): nothing would carry over, yet only its own category is offered.
USED_UP = {"quota_synced_at": datetime.now(timezone.utc), "quota_status": "expired", "quota_data_limit_bytes": 0}

class ChoicesTests(unittest.TestCase):
    def test_the_current_plan_comes_first_and_categories_keep_only_listed_ones(self) -> None:
        plans = [_plan(1, 10), _plan(2, 10, gb=100), _plan(3, None)]
        categories = [SimpleNamespace(id=10), SimpleNamespace(id=11)]
        choices = renewal_choices(plans, categories, current_plan_id=2)
        self.assertEqual(choices.current.id, 2)
        self.assertEqual([p.id for p in choices.options], [2, 1, 3])
        self.assertEqual([c.id for c in choices.categories], [10])
        self.assertEqual([p.id for p in choices.in_category(10)], [2, 1])
        self.assertEqual([p.id for p in choices.uncategorized], [3])
        self.assertIsNone(choices.category(11))

    def test_a_retired_plan_has_no_current_button(self) -> None:
        choices = renewal_choices([_plan(1, 10)], [SimpleNamespace(id=10)], current_plan_id=99)
        self.assertIsNone(choices.current)


class _RenewalFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        panel_history.clear()
        self.addCleanup(panel_history.clear)
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(5901)
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        await self.sim.type("/start")
        async with self.sim.Session() as session:
            me = await session.scalar(select(BotUser).where(BotUser.telegram_id == 5901))
            await add_rows(session, [
                BotUser(id=950, telegram_id=9500, referral_code="shop950", role="reseller"),
                BotUser(id=951, telegram_id=9510, referral_code="other951"),
                PlanCategory(id=10, name="اقتصادی", owner_reseller_id=None, audience="users"),
                PlanCategory(id=11, name="ویژه", owner_reseller_id=None, audience="users"),
                PlanCategory(id=12, name="خالی", owner_reseller_id=None, audience="users"),
                PlanCategory(id=13, name="فروشگاه دیگر", owner_reseller_id=950, audience="users"),
                Plan(id=1, name="ماهانه ۵۰", price=100, data_limit_gb=50, duration_days=30, category_id=10, is_active=True),
                Plan(id=2, name="ماهانه ۲۰", price=80, data_limit_gb=20, duration_days=30, category_id=10, is_active=True),
                Plan(id=3, name="سه‌ماهه", price=300, data_limit_gb=200, duration_days=90, category_id=11, is_active=True),
                Plan(id=4, name="بدون دسته", price=90, data_limit_gb=40, duration_days=30, is_active=True),
                Plan(id=5, name="پلن فروشگاه", price=90, data_limit_gb=40, duration_days=30, category_id=13,
                     owner_reseller_id=950, is_active=True),
            ])
            await session.flush()
            session.add_all([
                UserService(id=70, bot_user_id=me.id, plan_id=1, pg_username="me70", **USED_UP),
                UserService(id=71, bot_user_id=951, plan_id=1, pg_username="other71"),
            ])
            await session.commit()
        self.panel = [m for m in self.sim.telegram.visible() if m.from_bot][-1]

    async def tap(self, data: str) -> None:
        await self.sim._tap(self.sim.telegram.messages[self.panel.message_id], data)

    def buttons(self) -> list[tuple[str, str]]:
        return [b for row in self.sim.telegram.messages[self.panel.message_id].inline for b in row]


class GroupedRenewalTests(_RenewalFlow):
    async def test_the_current_plan_then_only_its_own_category(self) -> None:
        await self.tap("svc:renew:70")

        texts = [t for t, _ in self.buttons()]
        self.assertTrue(texts[0].startswith("🔄 پلن فعلی · ماهانه ۵۰"), texts)
        self.assertEqual(self.buttons()[0][1], "svc:renewpay:70:1")
        self.assertEqual([d for _, d in self.buttons() if d.startswith("svc:renewcat:")], ["svc:renewcat:70:10"])
        self.assertEqual(texts[1], "اقتصادی")
        for unrelated in ("ویژه", "سایر", "خالی", "فروشگاه دیگر"):
            self.assertNotIn(unrelated, texts)
        self.assertNotIn("سه‌ماهه", " ".join(texts))

    async def test_a_category_lists_its_plans_with_their_relation_and_back_returns(self) -> None:
        await self.tap("svc:renew:70")
        await self.tap("svc:renewcat:70:10")

        texts = [t for t, _ in self.buttons()]
        self.assertTrue(texts[0].startswith("🔄 پلن فعلی · ماهانه ۵۰"), texts)
        self.assertTrue(texts[1].startswith("⬇️ تنزل · ماهانه ۲۰"), texts)
        backs = [d for t, d in self.buttons() if BACK in t]
        self.assertEqual(backs, ["svc:renew:70"])
        await self.tap("svc:renew:70")
        self.assertEqual(self.buttons()[1][1], "svc:renewcat:70:10")

    async def test_another_category_does_not_open_from_an_old_button(self) -> None:
        await self.tap("svc:renew:70")
        before = self.buttons()
        for data in ("svc:renewcat:70:11", "svc:renewcat:70:none"):
            with self.subTest(data=data):
                await self.tap(data)
                self.assertEqual(self.buttons(), before)
        self.assertTrue(self.sim.telegram.alerts)

    async def test_another_shops_or_an_empty_category_does_not_open(self) -> None:
        await self.tap("svc:renew:70")
        before = self.buttons()
        for data in ("svc:renewcat:70:13", "svc:renewcat:70:12", "svc:renewcat:70:999"):
            with self.subTest(data=data):
                await self.tap(data)
                self.assertEqual(self.buttons(), before)
        self.assertNotIn("پلن فروشگاه", " ".join(t for t, _ in self.buttons()))
        self.assertTrue(self.sim.telegram.alerts)

    async def test_another_customers_service_does_not_open(self) -> None:
        await self.tap("svc:renewcat:70:10")
        before = self.buttons()
        await self.tap("svc:renewcat:71:10")
        self.assertEqual(self.buttons(), before)
        self.assertTrue(self.sim.telegram.alerts)


    async def test_an_empty_own_category_tells_the_customer_to_buy_a_new_service(self) -> None:
        async with self.sim.Session() as session:
            for plan_id in (1, 2):
                (await session.get(Plan, plan_id)).is_active = False
            await session.commit()
        await self.tap("svc:renew:70")
        self.assertEqual(self.sim.telegram.alerts[-1], renewal_unavailable_text(None))
        self.assertIn("«خرید سرویس»", self.sim.telegram.alerts[-1])
        self.assertNotIn("svc:renewpay:", " ".join(d for _, d in self.buttons()))


    async def test_a_service_whose_category_was_deleted_is_offered_every_plan(self) -> None:
        async with self.sim.Session() as session:
            await session.delete(await session.get(PlanCategory, 10))
            for plan_id in (1, 2):
                (await session.get(Plan, plan_id)).is_active = False
            await session.commit()
        await self.tap("svc:renew:70")
        data = " ".join(d for _, d in self.buttons())
        self.assertIn("svc:renewcat:70:11", data)
        self.assertIn("svc:renewcat:70:none", data)
        self.assertNotIn("svc:renewcat:70:13", data, "another shop's category is never offered")


class UngroupedRenewalTests(_RenewalFlow):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            for plan in (await session.scalars(select(Plan))).all():
                plan.category_id = None
            await session.commit()

    async def test_without_categories_every_plan_is_listed_as_before(self) -> None:
        await self.tap("svc:renew:70")
        data = [d for _, d in self.buttons() if d.startswith("svc:renew")]
        self.assertEqual(data[0], "svc:renewpay:70:1")
        self.assertEqual(sorted(data), ["svc:renewpay:70:1", "svc:renewpay:70:2", "svc:renewpay:70:3", "svc:renewpay:70:4"])


if __name__ == "__main__":
    unittest.main()


class LinkedServiceTests(_RenewalFlow):
    """A service linked from a subscription link is view-only: no renewal or add-on path opens."""

    async def test_no_renewal_or_add_on_opens_for_a_linked_service(self) -> None:
        async with self.sim.Session() as session:
            await session.execute(update(UserService).where(UserService.id == 70).values(remark="linked", pg_user_id=700))
            await session.commit()
        linked, renewal = "سرویس متصل‌شده فقط مشاهده است", "تمدید این سرویس از این مسیر ممکن نیست"
        for data, refusal in (("svc:renew:70", linked), ("svc:renewcat:70:10", linked), ("svc:renewpay:70:1", renewal),
                              ("svc:renewconfirm:70:1", linked), ("svc:addon:70", linked)):
            with self.subTest(data=data):
                self.sim.telegram.alerts.clear()
                await self.tap(data)
                self.assertIn(refusal, " ".join(self.sim.telegram.alerts))
        async with self.sim.Session() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(Order)), 0)
