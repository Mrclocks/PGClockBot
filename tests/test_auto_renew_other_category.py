"""Automatic renewal follows «تمدید از دسته‌های دیگر»: same plans as by hand, on fresh terms, never early."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import BotUser, Order, Plan, PlanCategory, ServiceAutomation
from app.services.renewal_category_settings import OTHER_CATEGORY_KEY
from app.services.service_automation import automation_settings, configure_automation, process_service_automation
from tests import test_service_automation as shared

PAY = {"pay_wallet_enabled": "1"}
OPEN = {**PAY, OTHER_CATEGORY_KEY: "1"}


class AutoRenewOtherCategoryTests(shared.AutomationTests):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            own, other = PlanCategory(name="حجمی", audience="users"), PlanCategory(name="نامحدود", audience="users")
            session.add_all([own, other])
            await session.flush()
            (await session.get(Plan, self.plan_id)).category_id = own.id
            foreign = Plan(name="foreign", price=300, duration_days=30, data_limit_gb=50, category_id=other.id, pg_group_ids="5,6")
            groupless = Plan(name="groupless", price=300, duration_days=30, data_limit_gb=50, category_id=other.id, pg_panel_groups=True)
            session.add_all([foreign, groupless])
            await session.commit()
            self.foreign_id, self.groupless_id = foreign.id, groupless.id
        # The order path reads the same shop settings as the automation.
        self.settings = dict(OPEN)
        for target in ("app.services.service_automation.get_all_settings", "app.services.service_renewals.get_all_settings"):
            patcher = patch(target, new=AsyncMock(side_effect=lambda *_a, **_k: dict(self.settings)))
            patcher.start()
            # The harness stops its list last in, first out; stopped after it, this one would leave the harness mock behind.
            self.patches.append(patcher)

    async def renew_choices(self) -> dict[int, bool]:
        async with self.Session() as session:
            data = await automation_settings(session, await session.get(BotUser, self.user_id), self.service_id)
        action = next(a for a in data["actions"] if a["action"] == "renew")
        return {c["id"]: c["other_category"] for c in action["choices"]}

    async def pick(self, plan_id: int) -> None:
        async with self.Session() as session:
            user = await session.get(BotUser, self.user_id)
            await configure_automation(session, user, self.service_id, "renew", enabled=True, choice_id=plan_id)

    async def run_once(self) -> None:
        async with self.Session() as session:
            await process_service_automation(session, self.service_id, self.bot)

    async def orders(self) -> list[Order]:
        async with self.Session() as session:
            return list(await session.scalars(select(Order).order_by(Order.id)))

    async def test_the_choices_follow_the_shops_setting(self) -> None:
        self.assertEqual(await self.renew_choices(), {self.plan_id: False, self.foreign_id: True})
        self.settings = dict(PAY)
        self.assertEqual(await self.renew_choices(), {self.plan_id: False})

    async def test_a_plan_that_may_not_be_renewed_onto_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            await self.pick(self.groupless_id)
        self.settings = dict(PAY)
        with self.assertRaises(ValueError):
            await self.pick(self.foreign_id)

    async def test_it_buys_once_and_moves_the_service_to_the_new_groups_afresh(self) -> None:
        await self.pick(self.foreign_id)
        await self.run_once()
        await self.run_once()
        (order,) = await self.orders()
        terms = json.loads(order.renewal_snapshot)
        self.assertEqual((order.plan_id, order.status, terms["group_ids"]), (self.foreign_id, "delivered", [5, 6]))
        self.assertEqual((terms["carry_volume"], terms["carry_time"]), (False, False))
        self.assertEqual(self.pg.info["group_ids"], [5, 6])
        async with self.Session() as session:
            self.assertEqual((await session.get(BotUser, self.user_id)).wallet_balance, 700)

    async def test_it_waits_for_the_end_even_when_the_shop_renews_ahead(self) -> None:
        self.settings = {**OPEN, "auto_renew_ahead_hours": "24"}
        soon = datetime.now(timezone.utc) + timedelta(hours=2)
        self.pg.info.update(expire=int(soon.timestamp()), used_traffic=0)
        await self.pick(self.foreign_id)
        await self.run_once()
        self.assertEqual(await self.orders(), [])

    async def test_turning_the_setting_off_stops_the_purchase(self) -> None:
        await self.pick(self.foreign_id)
        self.settings = dict(PAY)
        await self.run_once()
        self.assertEqual(await self.orders(), [])
        async with self.Session() as session:
            self.assertTrue((await session.get(ServiceAutomation, self.service_id)).renew_enabled)


# Only the set-up of the base class is reused; its own tests run in their file.
for _name in [name for name in dir(shared.AutomationTests) if name.startswith("test_")]:
    setattr(AutoRenewOtherCategoryTests, _name, None)
