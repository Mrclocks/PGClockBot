"""A shop turns automatic renewal, or one of its three purchases, off and on.

While off, customers do not see it, cannot turn it on and are not charged; a customer who had it on
is told once and keeps their choice, which runs again when the shop turns it back on.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.nav_inline import service_card_keyboard
from app.bot.reply_keyboards import REPLY_ACTION_SVC_AUTO, _service_action_entries
from app.db.models import BotUser, ResellerSetting, ServiceAutomation, Setting
from app.services.auto_renew_settings import ENABLED_KEY, ACTION_KEYS, offered_actions
from app.services.service_automation import (
    PAUSED_CODE,
    SHOP_OFF,
    Switches,
    actions_for_exhaustion,
    automation_settings,
    configure_automation,
    shop_offered_actions,
)
from app.services.users import clear_settings_cache, get_all_settings, set_settings_bulk
from tests import test_service_automation as automation_harness
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

SHOP_ID = 5  # the shop of SHOP_SESSION in RoutesHarness
OTHER_SHOP_ID = 6
OFF = {ENABLED_KEY: "0"}


class OfferedActionsTests(unittest.TestCase):
    def test_everything_is_offered_by_default(self) -> None:
        self.assertEqual(offered_actions({}), {"renew", "duration", "volume"})

    def test_the_main_switch_turns_every_purchase_off(self) -> None:
        self.assertEqual(offered_actions({**OFF, ACTION_KEYS["renew"]: "1"}), frozenset())

    def test_one_purchase_can_be_turned_off_alone(self) -> None:
        self.assertEqual(offered_actions({ACTION_KEYS["volume"]: "0"}), {"renew", "duration"})

    def test_a_purchase_the_shop_paused_falls_back_to_renewal_when_time_runs_out(self) -> None:
        row = ServiceAutomation(renew_enabled=True, duration_enabled=True, volume_enabled=False)
        self.assertEqual(actions_for_exhaustion(Switches.of(row, frozenset({"renew"})), True, False), ["renew"])
        self.assertEqual(actions_for_exhaustion(Switches.of(row, frozenset()), True, True), [])


class ServiceKeyboardTests(unittest.TestCase):
    @staticmethod
    def callbacks(markup) -> list[str]:
        return [button.callback_data for row in markup.inline_keyboard for button in row]

    def test_service_card_hides_the_button_while_the_shop_has_it_off(self) -> None:
        self.assertIn("svc:auto:7", self.callbacks(service_card_keyboard(7, {})))
        off = self.callbacks(service_card_keyboard(7, dict(OFF)))
        self.assertNotIn("svc:auto:7", off)
        self.assertIn("svc:more:7", off)

    def test_reply_keyboard_hides_the_button_while_the_shop_has_it_off(self) -> None:
        self.assertIn(REPLY_ACTION_SVC_AUTO, [action for action, _label in _service_action_entries({})])
        self.assertNotIn(REPLY_ACTION_SVC_AUTO, [action for action, _label in _service_action_entries(dict(OFF))])


class ShopSwitchAutomationTests(unittest.IsolatedAsyncioTestCase):
    """The service automation harness, with the shop's settings under the test's control."""

    asyncSetUp_base = automation_harness.AutomationTests.asyncSetUp
    asyncTearDown_base = automation_harness.AutomationTests.asyncTearDown
    enable = automation_harness.AutomationTests.enable
    tick = automation_harness.AutomationTests.tick
    snapshot = automation_harness.AutomationTests.snapshot

    async def asyncSetUp(self) -> None:
        await self.asyncSetUp_base()
        self.ui = {"pay_wallet_enabled": "1"}
        self.settings_patch = patch(
            "app.services.service_automation.get_all_settings",
            new=AsyncMock(side_effect=lambda *_a, **_k: dict(self.ui)),
        )
        self.settings_patch.start()

    async def asyncTearDown(self) -> None:
        self.settings_patch.stop()
        await self.asyncTearDown_base()

    async def user(self, session) -> BotUser:
        return await session.get(BotUser, self.user_id)

    async def test_customer_cannot_turn_it_on_while_the_shop_has_it_off(self) -> None:
        self.ui.update(OFF)
        with self.assertRaisesRegex(ValueError, SHOP_OFF):
            await self.enable()
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, SHOP_OFF):
                await automation_settings(session, await self.user(session), self.service_id)
        self.assertIsNone((await self.snapshot())[1])

    async def test_a_purchase_the_shop_turned_off_is_hidden_and_refused(self) -> None:
        self.ui[ACTION_KEYS["volume"]] = "0"
        with self.assertRaisesRegex(ValueError, SHOP_OFF):
            await self.enable("volume")
        await self.enable("renew")
        async with self.Session() as session:
            screen = await automation_settings(session, await self.user(session), self.service_id)
        self.assertNotIn("volume", [item["action"] for item in screen["actions"]])

    async def test_customer_can_still_turn_off_a_paused_purchase(self) -> None:
        await self.enable()
        self.ui.update(OFF)
        async with self.Session() as session:
            await configure_automation(session, await self.user(session), self.service_id, "renew", enabled=False)
        self.assertFalse((await self.snapshot())[1].renew_enabled)

    async def test_paused_renewal_charges_nothing_tells_once_and_resumes_with_the_same_plan(self) -> None:
        await self.enable()
        self.ui.update(OFF)
        await self.tick()
        await self.tick()
        user, row, orders, ledger = await self.snapshot()
        self.assertEqual((user.wallet_balance, orders, ledger), (1000, [], []))
        self.assertEqual(self.bot.send_message.await_count, 1)
        notice = self.bot.send_message.await_args
        self.assertIn("متوقف", notice.args[1])
        markup = notice.kwargs["reply_markup"]
        self.assertNotIn("svc:auto", str([b.callback_data for r in markup.inline_keyboard for b in r]))
        self.assertTrue(row.renew_enabled)
        self.assertEqual((row.renew_plan_id, row.renew_notice), (self.plan_id, PAUSED_CODE))
        self.assertEqual(self.pg.writes, [])

        self.ui.pop(ENABLED_KEY)
        await self.tick()
        user, row, orders, _ledger = await self.snapshot()
        self.assertEqual(user.wallet_balance, 800)
        self.assertEqual([order.status for order in orders], ["delivered"])

    async def test_a_second_pause_tells_the_customer_again(self) -> None:
        await self.enable()
        self.pg.info.update(expire=None, used_traffic=0)
        self.ui.update(OFF)
        await self.tick()
        self.ui.pop(ENABLED_KEY)
        await self.tick()
        self.ui.update(OFF)
        await self.tick()
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_paused_purchases_send_one_notice_for_the_service(self) -> None:
        await self.enable("renew")
        await self.enable("volume")
        self.ui.update(OFF)
        await self.tick()
        await self.tick()
        self.assertEqual(self.bot.send_message.await_count, 1)
        row = (await self.snapshot())[1]
        self.assertEqual((row.renew_notice, row.volume_notice), (PAUSED_CODE, PAUSED_CODE))

    async def test_paused_volume_pack_lets_the_renewal_run(self) -> None:
        await self.enable("renew")
        await self.enable("volume")
        self.pg.info.update(expire=None)
        self.ui[ACTION_KEYS["volume"]] = "0"
        await self.tick()
        _user, _row, orders, _ledger = await self.snapshot()
        self.assertEqual([order.note.split(":")[0] for order in orders], ["renew"])


class ShopIsolationTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def offered(self, shop_id: int | None) -> frozenset[str]:
        clear_settings_cache()
        async with self.sessions() as session:
            return await shop_offered_actions(session, shop_id)

    async def post(self, payload: dict, path: str, data: dict[str, str]) -> int:
        cookie = f"session={self.signer.dumps(payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        response = await self.client.post(path, headers=headers, data=data)
        return response.status_code

    async def test_one_shop_turning_it_off_leaves_the_platform_and_other_shops_on(self) -> None:
        async with self.sessions() as session:
            await set_settings_bulk(session, dict(OFF), reseller_id=SHOP_ID)
        self.assertEqual(await self.offered(SHOP_ID), frozenset())
        self.assertEqual(await self.offered(OTHER_SHOP_ID), {"renew", "duration", "volume"})
        self.assertEqual(await self.offered(None), {"renew", "duration", "volume"})

    async def test_service_settings_page_has_the_switches(self) -> None:
        page = (await self.call(SHOP_SESSION, "GET", "/shop-settings?tab=service_actions")).text
        for key in (ENABLED_KEY, *ACTION_KEYS.values(), "auto_renew_ahead_hours", "auto_renew_offer_enabled"):
            self.assertIn(f'name="s_{key}"', page)
        alerts = (await self.call(OWNER_SESSION, "GET", "/settings?tab=customer_alerts")).text
        self.assertNotIn('name="s_auto_renew_ahead_hours"', alerts)

    async def test_shop_turns_it_off_from_the_service_settings_page_for_itself_only(self) -> None:
        data = {f"s_{ACTION_KEYS['renew']}": "1", "s_auto_renew_ahead_hours": "500"}
        self.assertEqual(await self.post(SHOP_SESSION, "/shop-settings?tab=service_actions", data), 303)
        self.assertEqual(await self.offered(SHOP_ID), frozenset())
        self.assertEqual(await self.offered(OTHER_SHOP_ID), {"renew", "duration", "volume"})
        self.assertEqual(await self.offered(None), {"renew", "duration", "volume"})
        async with self.sessions() as session:
            platform = {key for key, in (await session.execute(select(Setting.key))).all()}
            shops = {int(shop) for shop, in (await session.execute(select(ResellerSetting.reseller_user_id))).all()}
            stored = await get_all_settings(session, reseller_id=SHOP_ID)
        self.assertNotIn(ENABLED_KEY, platform)
        self.assertEqual(shops, {SHOP_ID})
        self.assertEqual(stored["auto_renew_ahead_hours"], "72")


if __name__ == "__main__":
    unittest.main()
