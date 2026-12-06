"""The messages a customer gets about their own service have their own settings page in «مشتری و سرویس».

Customer alerts (low traffic and time, auto-renew, staff action and cleanup notices) used to share the
«هشدارها» page with the staff's own Telegram alerts. They now live on ``customer_alerts``; each page saves
only its own fields, so saving one never switches off a toggle of the other.
"""

from __future__ import annotations

import unittest

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import ResellerSetting, Setting
from app.services.message_variables import DOMAIN_SERVICE_NOTICE, DOMAIN_USAGE_ALERT, domain_settings_href
from app.services.resellers import RESELLER_SETTINGS_TABS
from app.services.settings_hub import TAB_DESCRIPTIONS, TAB_ICONS
from app.services.settings_tab_groups import CUSTOMER_AREA, group_settings_tabs, settings_area_of
from app.services.users import SETTINGS_TABS, clear_settings_cache, get_all_settings, keys_for_tab
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

SHOP_ID = 5  # the shop of SHOP_SESSION in RoutesHarness
OTHER_SHOP_ID = 6
CUSTOMER_FIELDS = (
    "user_alert_low_enabled",
    "user_alert_traffic_text",
    "auto_renew_offer_enabled",
    "notice_text_service_renew",
    "notice_text_cleanup_warning",
)
OWNER_ONLY_FIELDS = ("one_tap_renew_enabled", "pg_link_watchdog_enabled")


class CustomerAlertsLayoutTests(unittest.TestCase):
    def test_customer_alerts_is_a_service_page_of_the_customer_area(self) -> None:
        self.assertEqual(settings_area_of("customer_alerts"), CUSTOMER_AREA)
        for tabs in (SETTINGS_TABS, RESELLER_SETTINGS_TABS):
            with self.subTest(tabs=len(tabs)):
                groups = group_settings_tabs(tabs, "customer_alerts", area=CUSTOMER_AREA)
                service = next(group for group in groups if group.key == "service")
                self.assertIn("customer_alerts", [tab.key for tab in service.tabs])
                self.assertTrue(service.is_active)
        self.assertTrue(TAB_DESCRIPTIONS["customer_alerts"])
        self.assertTrue(TAB_ICONS["customer_alerts"])

    def test_customer_fields_belong_to_customer_alerts_only(self) -> None:
        customer = keys_for_tab("customer_alerts")
        staff = keys_for_tab("notifications")
        self.assertFalse(customer & staff)
        for key in CUSTOMER_FIELDS:
            self.assertIn(key, customer)
        for key in OWNER_ONLY_FIELDS:
            self.assertIn(key, staff)

    def test_message_variable_links_open_customer_alerts(self) -> None:
        for domain in (DOMAIN_USAGE_ALERT, DOMAIN_SERVICE_NOTICE):
            self.assertEqual(domain_settings_href(domain, "/shop-settings"), "/shop-settings?tab=customer_alerts")


class CustomerAlertsPageTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def post(self, payload: dict, path: str, data: dict[str, str]) -> int:
        cookie = f"session={self.signer.dumps(payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        response = await self.client.post(path, headers=headers, data=data)
        return response.status_code

    async def stored(self, shop_id: int | None) -> dict[str, str]:
        clear_settings_cache()
        async with self.sessions() as session:
            return await get_all_settings(session, reseller_id=shop_id)

    async def test_owner_customer_alerts_page_shows_customer_fields_only(self) -> None:
        page = (await self.call(OWNER_SESSION, "GET", "/settings?tab=customer_alerts")).text
        staff_page = (await self.call(OWNER_SESSION, "GET", "/settings?tab=notifications")).text
        for key in CUSTOMER_FIELDS:
            self.assertIn(f'name="s_{key}"', page)
            self.assertNotIn(f'name="s_{key}"', staff_page)
        for key in OWNER_ONLY_FIELDS:
            self.assertNotIn(f'name="s_{key}"', page)
            self.assertIn(f'name="s_{key}"', staff_page)
        self.assertIn('action="/settings?tab=customer_alerts"', page)

    async def test_shop_alerts_page_no_longer_shows_customer_fields(self) -> None:
        staff_page = (await self.call(SHOP_SESSION, "GET", "/shop-settings?tab=notifications")).text
        page = (await self.call(SHOP_SESSION, "GET", "/shop-settings?tab=customer_alerts")).text
        for key in CUSTOMER_FIELDS:
            self.assertNotIn(f'name="s_{key}"', staff_page)
            self.assertIn(f'name="s_{key}"', page)
        for key in OWNER_ONLY_FIELDS:
            self.assertNotIn(f'name="s_{key}"', page)
        self.assertNotIn("گروه تنظیمات یافت نشد", staff_page)

    async def test_saving_customer_alerts_keeps_owner_operations_switches_on(self) -> None:
        status = await self.post(OWNER_SESSION, "/settings?tab=customer_alerts", {"s_user_alert_low_enabled": "1"})
        self.assertEqual(status, 303)
        stored = await self.stored(None)
        self.assertEqual(stored["user_alert_low_enabled"], "1")
        self.assertEqual(stored["one_tap_renew_enabled"], "1")
        self.assertEqual(stored["funnel_tracking_enabled"], "1")

    async def test_saving_operations_keeps_customer_alert_switches(self) -> None:
        async with self.sessions() as session:
            session.add(Setting(key="user_alert_low_enabled", value="1"))
            await session.commit()
        status = await self.post(OWNER_SESSION, "/settings?tab=notifications", {"s_one_tap_renew_enabled": "1"})
        self.assertEqual(status, 303)
        self.assertEqual((await self.stored(None))["user_alert_low_enabled"], "1")

    async def test_shop_save_stays_in_its_own_shop_and_skips_owner_fields(self) -> None:
        data = {"s_user_alert_low_enabled": "1", "s_pg_link_watchdog_enabled": "0", "s_one_tap_renew_enabled": "0"}
        status = await self.post(SHOP_SESSION, "/shop-settings?tab=customer_alerts", data)
        self.assertEqual(status, 303)
        async with self.sessions() as session:
            rows = (
                await session.execute(select(ResellerSetting.reseller_user_id, ResellerSetting.key))
            ).all()
            platform = (await session.execute(select(Setting.key, Setting.value))).all()
        self.assertIn((SHOP_ID, "user_alert_low_enabled"), {(int(shop), key) for shop, key in rows})
        self.assertFalse({key for shop, key in rows} & set(OWNER_ONLY_FIELDS))
        self.assertNotIn(OTHER_SHOP_ID, {int(shop) for shop, _key in rows})
        self.assertNotIn(("user_alert_low_enabled", "1"), set(platform))
        self.assertEqual((await self.stored(OTHER_SHOP_ID))["user_alert_low_enabled"], (await self.stored(None))["user_alert_low_enabled"])


if __name__ == "__main__":
    unittest.main()
