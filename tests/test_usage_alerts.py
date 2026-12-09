"""Low-time and low-volume alerts: add-on pack, one-tap renewal and wallet top-up offers, per shop."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputRichBlockTable

from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    Base,
    BotUser,
    Plan,
    PlanCategory,
    ResellerProfile,
    ServiceAddonPack,
    ServiceAutomation,
    ShopWallet,
    UserService,
)
from app.jobs import scheduler as jobs
from app.services.alert_thresholds import AlertThreshold
from app.services.service_automation import TOPUP_CALLBACK, notify_once
from app.services.support_button import SUPPORT_NOTICE_CALLBACK
from app.services.usage_alert_rich import TIME_LEFT_LABEL, TRAFFIC_LEFT_LABEL
from app.services.usage_alerts import AlertExtras, RenewQuote, alert_extras, quote_note, time_alert_markup, traffic_alert_markup

# Every alert ends with the customer's services and support (customer_notice_buttons.help_row).
HELP = ["nto:svc:list", SUPPORT_NOTICE_CALLBACK]
# A short wallet is offered exactly its shortfall, rounded up to the smallest top-up.
TOPUP_1000 = "nv:w:amt:1000"
from app.services.users import _SETTINGS_CACHE, clear_settings_cache, set_setting
from tests.postgres_support import scoped_async_engine


def text_only_bot() -> AsyncMock:
    """A bot whose chat refuses rich messages, so the job sends the HTML alert these tests read."""
    bot = AsyncMock()
    bot.send_rich_message.side_effect = TelegramBadRequest(method=MagicMock(), message="rich messages are not supported")
    return bot


def buttons(markup) -> list[str]:
    return [b.callback_data for row in (markup.inline_keyboard if markup else []) for b in row]


class AlertCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = self.Session()
        _SETTINGS_CACHE.clear()
        self.now = datetime.now(timezone.utc)
        self.session.add_all([
            BotUser(id=2, telegram_id=1002, referral_code="shop2", role="reseller"),
            BotUser(id=3, telegram_id=1003, referral_code="shop3", role="reseller"),
        ])
        await self.session.flush()
        self.session.add_all([
            BotUser(id=1, telegram_id=1001, referral_code="c1", wallet_balance=5000),
            BotUser(id=4, telegram_id=1004, referral_code="c4", reseller_id=2, wallet_balance=9000),
            BotUser(id=5, telegram_id=1005, referral_code="c5", reseller_id=3),
            Plan(id=1, name="Platform plan", price=300, duration_days=30, data_limit_gb=10),
            Plan(id=2, name="Shop plan", price=200, duration_days=30, data_limit_gb=10, owner_reseller_id=2),
            Plan(id=3, name="Shop3 plan", price=200, duration_days=30, data_limit_gb=10, owner_reseller_id=3),
        ])
        await self.session.flush()
        created = self.now - timedelta(days=29)
        self.session.add_all([
            UserService(id=10, bot_user_id=1, plan_id=1, pg_user_id=500, pg_username="plat", subscription_token="tokplat", created_at=created),
            UserService(id=11, bot_user_id=4, plan_id=2, pg_user_id=501, pg_username="shop2svc", shop_id=2, subscription_token="tokshop2", created_at=created),
            UserService(id=12, bot_user_id=5, plan_id=3, pg_user_id=502, pg_username="shop3svc", shop_id=3, subscription_token="tokshop3", created_at=created),
        ])
        await self.session.flush()
        self.session.add_all([
            ServiceAutomation(service_id=10, shop_id=None, renew_enabled=True, renew_plan_id=1),
            ServiceAutomation(service_id=11, shop_id=2, renew_enabled=True, renew_plan_id=2),
            ServiceAutomation(service_id=12, shop_id=3, renew_enabled=True, renew_plan_id=3),
        ])
        # The platform wallet is rich, but the shop purses are empty: only the shop purse may count.
        self.session.add(ShopWallet(user_id=4, reseller_id=2, balance=50))
        await self.session.commit()

    async def asyncTearDown(self):
        await self.session.close()
        await self.engine.dispose()
        clear_settings_cache()

    async def service(self, service_id):
        return await self.session.get(UserService, service_id)


class AlertExtrasTests(AlertCase):
    async def test_a_shop_counts_only_its_own_volume_packs(self):
        self.session.add(ServiceAddonPack(name="Shop2 pack", kind="volume", amount=5, price=100, owner_reseller_id=2, is_active=True))
        await self.session.commit()
        for shop_id, service_id, expected in ((2, 11, True), (3, 12, False), (None, 10, False)):
            extras = await alert_extras(self.session, [await self.service(service_id)], shop_id=shop_id)
            self.assertEqual(extras.sells_volume_packs, expected, shop_id)

    async def test_a_stale_plan_from_another_catalog_is_ignored_instead_of_breaking_the_batch(self):
        await self.session.execute(ServiceAutomation.__table__.update().where(ServiceAutomation.service_id == 11).values(renew_plan_id=3))
        await self.session.commit()
        extras = await alert_extras(self.session, [await self.service(11)], shop_id=2)
        self.assertEqual(extras.renew_shortfalls, {})

    async def test_inactive_and_duration_packs_do_not_count(self):
        self.session.add_all([
            ServiceAddonPack(name="Off", kind="volume", amount=5, price=100, owner_reseller_id=2, is_active=False),
            ServiceAddonPack(name="Days", kind="duration", amount=5, price=100, owner_reseller_id=2, is_active=True),
        ])
        await self.session.commit()
        self.assertFalse((await alert_extras(self.session, [await self.service(11)], shop_id=2)).sells_volume_packs)

    async def test_shortfall_uses_the_wallet_of_that_shop_only(self):
        extras = await alert_extras(self.session, [await self.service(11)], shop_id=2)
        self.assertEqual(extras.renew_shortfalls, {11: 200})
        other = await alert_extras(self.session, [await self.service(12)], shop_id=3)
        self.assertEqual(other.renew_shortfalls, {12: 200})

    async def test_no_shortfall_warning_while_the_shop_has_renewal_off(self):
        for ui in ({"auto_renew_enabled": "0"}, {"auto_renew_renew_enabled": "0"}):
            extras = await alert_extras(self.session, [await self.service(11)], shop_id=2, ui=ui)
            self.assertEqual(extras.renew_shortfalls, {}, ui)

    async def test_platform_wallet_pays_the_platform_renewal(self):
        self.assertEqual((await alert_extras(self.session, [await self.service(10)], shop_id=None)).renew_shortfalls, {})
        await self.session.execute(BotUser.__table__.update().where(BotUser.id == 1).values(wallet_balance=100))
        await self.session.commit()
        self.assertEqual((await alert_extras(self.session, [await self.service(10)], shop_id=None)).renew_shortfalls, {10: 300})

    async def test_enough_balance_automation_off_or_review_means_no_shortfall(self):
        await self.session.execute(ShopWallet.__table__.update().values(balance=500))
        await self.session.commit()
        self.assertEqual((await alert_extras(self.session, [await self.service(11)], shop_id=2)).renew_shortfalls, {})
        await self.session.execute(ShopWallet.__table__.update().values(balance=0))
        await self.session.execute(ServiceAutomation.__table__.update().where(ServiceAutomation.service_id == 11).values(renew_enabled=False))
        await self.session.commit()
        self.assertEqual((await alert_extras(self.session, [await self.service(11)], shop_id=2)).renew_shortfalls, {})
        await self.session.execute(ServiceAutomation.__table__.update().where(ServiceAutomation.service_id == 11).values(renew_enabled=True, needs_review=True))
        await self.session.commit()
        self.assertEqual((await alert_extras(self.session, [await self.service(11)], shop_id=2)).renew_shortfalls, {})

    async def categorize(self, *, active: dict[int, bool]) -> None:
        """Puts shop 2's plan 2 in category 20 and adds plans 4/5 to it, active as asked."""
        self.session.add(PlanCategory(id=20, name="حجمی", owner_reseller_id=2, audience="users"))
        await self.session.flush()
        (await self.session.get(Plan, 2)).category_id = 20
        self.session.add_all([
            Plan(id=4, name="Shop plan 50", price=400, duration_days=30, data_limit_gb=50, owner_reseller_id=2,
                 category_id=20, is_active=active.get(4, False)),
            # Another shop's plan in the same category id never makes shop 2's service renewable.
            Plan(id=5, name="Shop3 copy", price=400, duration_days=30, data_limit_gb=50, owner_reseller_id=3,
                 category_id=20, is_active=True),
        ])
        await self.session.commit()

    async def test_a_service_whose_category_has_no_active_plan_is_not_renewable(self):
        await self.categorize(active={})
        (await self.session.get(Plan, 2)).is_active = False
        await self.session.commit()
        extras = await alert_extras(self.session, [await self.service(11)], shop_id=2)
        self.assertEqual(extras.not_renewable, {11})

    async def test_another_active_plan_in_the_category_keeps_the_service_renewable(self):
        await self.categorize(active={4: True})
        (await self.session.get(Plan, 2)).is_active = False
        await self.session.commit()
        extras = await alert_extras(self.session, [await self.service(11)], shop_id=2)
        self.assertEqual(extras.not_renewable, set())

    async def test_an_uncategorized_plan_is_always_renewable(self):
        (await self.session.get(Plan, 2)).is_active = False
        await self.session.commit()
        extras = await alert_extras(self.session, [await self.service(11)], shop_id=2)
        self.assertEqual(extras.not_renewable, set())

    async def test_a_batch_costs_a_fixed_number_of_queries(self):
        services = [await self.service(11)] * 1
        statements = []
        event.listen(self.engine.sync_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        await alert_extras(self.session, services, shop_id=2)
        small = len(statements)
        statements.clear()
        await alert_extras(self.session, [await self.service(11)] * 40, shop_id=2)
        self.assertEqual(len(statements), small)


class RenewQuoteTests(AlertCase):
    async def test_the_quote_is_the_shop_price_and_the_shop_wallet(self):
        extras = await alert_extras(self.session, [await self.service(11)], shop_id=2)
        self.assertEqual(extras.renew_quotes, {11: RenewQuote(price=200, balance=50)})
        # Automatic renewal is on and short, so the alert keeps its warning; the quote states the gap.
        self.assertIn("کیف پول برای تمدید", extras.note_for(11))
        self.assertIn("150", quote_note(extras.renew_quotes[11]))

    async def test_a_customer_without_automation_still_sees_the_price_and_a_shortfall_top_up(self):
        await self.session.execute(ServiceAutomation.__table__.update().values(renew_enabled=False))
        await self.session.commit()
        extras = await alert_extras(self.session, [await self.service(11)], shop_id=2)
        self.assertIn("تمدید همین پلن", extras.note_for(11))
        self.assertIn("کم دارید", extras.note_for(11))
        self.assertEqual(extras.topup_amount(11), 1000)

    async def test_enough_wallet_shows_the_price_without_a_top_up(self):
        extras = await alert_extras(self.session, [await self.service(10)], shop_id=None)
        self.assertEqual(extras.renew_quotes[10], RenewQuote(price=300, balance=5000))
        self.assertNotIn("کم دارید", extras.note_for(10))
        self.assertIsNone(extras.topup_amount(10))

    async def test_preview_off_wallet_off_free_and_foreign_plans(self):
        off = await alert_extras(self.session, [await self.service(10)], shop_id=None, ui={"user_alert_price_preview_enabled": "0"})
        self.assertEqual((off.renew_quotes, off.note_for(10)), ({}, ""))
        no_wallet = await alert_extras(self.session, [await self.service(10)], shop_id=None, ui={"pay_wallet_enabled": "0"})
        self.assertEqual(no_wallet.renew_quotes[10].balance, None)
        self.assertNotIn("کیف پول", no_wallet.note_for(10))
        await self.session.execute(Plan.__table__.update().where(Plan.id == 1).values(price=0))
        await self.session.execute(UserService.__table__.update().where(UserService.id == 11).values(plan_id=3))
        await self.session.commit()
        self.assertEqual((await alert_extras(self.session, [await self.service(10)], shop_id=None)).renew_quotes, {})
        # Service 11 now points at shop 3's plan: shop 2 never quotes another catalog's price.
        self.assertEqual((await alert_extras(self.session, [await self.service(11)], shop_id=2)).renew_quotes, {})

    async def test_a_linked_service_gets_no_quote(self):
        await self.session.execute(UserService.__table__.update().where(UserService.id == 10).values(remark="linked"))
        await self.session.commit()
        self.assertEqual((await alert_extras(self.session, [await self.service(10)], shop_id=None)).renew_quotes, {})


class AlertMarkupTests(unittest.TestCase):
    UI = {"one_tap_renew_enabled": "1"}

    def test_time_alert_offers_renewal_and_topup_only_when_short(self):
        self.assertEqual(buttons(time_alert_markup(self.UI, 7, AlertExtras())), ["nto:svc:renew:7", *HELP])
        short = AlertExtras(renew_shortfalls={7: 100})
        self.assertEqual(buttons(time_alert_markup(self.UI, 7, short)), ["nto:svc:renew:7", TOPUP_1000, *HELP])
        self.assertEqual(buttons(time_alert_markup({"one_tap_renew_enabled": "0"}, 7, AlertExtras())), HELP)

    def test_traffic_alert_offers_the_pack_renewal_and_topup(self):
        extras = AlertExtras(sells_volume_packs=True, renew_shortfalls={7: 100})
        self.assertEqual(
            buttons(traffic_alert_markup(self.UI, 7, extras)), ["nto:svc:addon:7:volume", "nto:svc:renew:7", TOPUP_1000, *HELP]
        )
        self.assertEqual(buttons(traffic_alert_markup(self.UI, 7, AlertExtras())), ["nto:svc:renew:7", *HELP])
        self.assertEqual(
            buttons(traffic_alert_markup({"one_tap_renew_enabled": "0"}, 7, AlertExtras(sells_volume_packs=True))),
            ["nto:svc:addon:7:volume", *HELP],
        )
        self.assertEqual(buttons(traffic_alert_markup({"one_tap_renew_enabled": "0"}, 7, AlertExtras())), HELP)

    def test_a_service_that_cannot_be_renewed_is_offered_a_new_purchase(self):
        stranded = AlertExtras(sells_volume_packs=True, renew_shortfalls={7: 100}, not_renewable={7})
        self.assertEqual(buttons(time_alert_markup(self.UI, 7, stranded)), ["nto:shop:list", *HELP])
        self.assertEqual(
            buttons(traffic_alert_markup(self.UI, 7, stranded)), ["nto:svc:addon:7:volume", "nto:shop:list", *HELP]
        )
        self.assertEqual(buttons(time_alert_markup(self.UI, 8, stranded)), ["nto:svc:renew:8", *HELP])

    def test_only_the_short_service_gets_the_wallet_note(self):
        extras = AlertExtras(renew_shortfalls={7: 100})
        self.assertIn("کیف پول", extras.note_for(7))
        self.assertEqual(extras.note_for(8), "")


class AutomationNoticeTests(AlertCase):
    async def notice_markup(self, code):
        bot = AsyncMock()
        row = await self.session.get(ServiceAutomation, 10)
        await notify_once(self.session, row, await self.service(10), await self.session.get(BotUser, 1), bot, "renew", code, "body")
        return bot.send_message.await_args.kwargs["reply_markup"]

    async def test_the_insufficient_wallet_notice_offers_a_topup(self):
        self.assertEqual(buttons(await self.notice_markup("low_wallet")), [TOPUP_CALLBACK, "nto:svc:auto:10"])

    async def test_a_review_notice_adds_the_support_button(self):
        self.assertEqual(buttons(await self.notice_markup("review")), ["nto:svc:auto:10", "nto:nv:s:home"])

    async def test_other_notices_keep_their_single_button(self):
        self.assertEqual(buttons(await self.notice_markup("insufficient")), ["nto:svc:auto:10"])


class AlertJobTests(AlertCase):
    def info(self, *, traffic_low: bool):
        used, limit = (95, 100) if traffic_low else (10, 100)
        return {
            "status": "active", "expire": (self.now + timedelta(days=1)).isoformat(),
            "used_traffic": used, "data_limit": limit,
        }

    async def run_job(self, *, traffic_low=True):
        async with self.Session() as session:
            await set_setting(session, "user_alert_low_enabled", "1")
            await set_setting(session, "one_tap_renew_enabled", "1")
        clear_settings_cache()
        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=lambda token: self.info(traffic_low=traffic_low)))
        bot = text_only_bot()
        with patch.object(jobs, "SessionLocal", self.Session), patch.object(jobs, "get_pg", return_value=pg):
            await jobs.check_expiring_services(bot)
        return bot

    def sent(self, bot):
        return {call.args[0]: call for call in bot.send_message.await_args_list}

    async def test_a_service_whose_alerts_the_customer_muted_gets_no_message_and_stays_armed(self):
        await self.session.execute(UserService.__table__.update().where(UserService.id == 10).values(alerts_muted=True))
        await self.session.commit()
        bot = await self.run_job()
        self.assertEqual([c for c in bot.send_message.await_args_list if c.args[0] == 1001], [])
        async with self.Session() as session:
            service = await session.get(UserService, 10)
            self.assertFalse(service.notified_traffic)
            self.assertFalse(service.notified_expire)

    async def run_with_thresholds(self, *, info: dict, settings: dict[str, str]) -> list[str]:
        async with self.Session() as session:
            await set_setting(session, "user_alert_low_enabled", "1")
            for key, value in settings.items():
                await set_setting(session, key, value)
        clear_settings_cache()
        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(return_value=info))
        bot = text_only_bot()
        with patch.object(jobs, "SessionLocal", self.Session), patch.object(jobs, "get_pg", return_value=pg):
            await jobs.check_expiring_services(bot)
        return [c.args[1] for c in bot.send_message.await_args_list if c.args[0] == 1001]

    async def test_alerts_read_the_services_in_one_panel_list_call(self):
        async with self.Session() as session:
            await set_setting(session, "user_alert_low_enabled", "1")
        clear_settings_cache()
        names = {500: "plat", 501: "shop2svc", 502: "shop3svc"}

        async def list_users_by_ids(ids):
            return {"users": [{"id": i, "username": names[i], **self.info(traffic_low=True)} for i in ids if i in names]}

        pg = SimpleNamespace(
            list_users_by_ids=AsyncMock(side_effect=list_users_by_ids),
            subscription_info=AsyncMock(side_effect=AssertionError("one lookup per service")),
        )
        bot = text_only_bot()
        with patch.object(jobs, "SessionLocal", self.Session), patch.object(jobs, "get_pg", return_value=pg):
            await jobs.check_expiring_services(bot)
        # One list call for the alert pass and one for the re-arm sweep that follows it.
        self.assertEqual(pg.list_users_by_ids.await_count, 2)
        self.assertEqual(pg.subscription_info.await_count, 0)
        self.assertEqual(len([c for c in bot.send_message.await_args_list if c.args[0] == 1001]), 2)

    async def test_no_database_connection_is_held_while_the_panel_and_telegram_are_called(self):
        async with self.Session() as session:
            await set_setting(session, "user_alert_low_enabled", "1")
        clear_settings_cache()
        held = {"connections": 0}
        pool = self.engine.sync_engine.pool

        def checked_out(*_args) -> None:
            held["connections"] += 1

        def checked_in(*_args) -> None:
            held["connections"] -= 1

        event.listen(pool, "checkout", checked_out)
        event.listen(pool, "checkin", checked_in)
        self.addCleanup(event.remove, pool, "checkout", checked_out)
        self.addCleanup(event.remove, pool, "checkin", checked_in)
        seen: dict[str, list[int]] = {"panel": [], "telegram": []}

        async def subscription_info(token):
            seen["panel"].append(held["connections"])
            return self.info(traffic_low=True)

        async def send_message(*args, **kwargs):
            seen["telegram"].append(held["connections"])
            return SimpleNamespace(message_id=len(seen["telegram"]))

        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=subscription_info))
        bot = text_only_bot()
        bot.send_message.side_effect = send_message
        await self.session.close()  # the fixture's own session must not count as held by the job
        with patch.object(jobs, "SessionLocal", self.Session), patch.object(jobs, "get_pg", return_value=pg):
            await jobs.check_expiring_services(bot)
        self.assertTrue(seen["panel"])
        self.assertTrue(seen["telegram"])
        self.assertEqual((set(seen["panel"]), set(seen["telegram"])), ({0}, {0}))
        async with self.Session() as session:
            service = await session.get(UserService, 10)
            self.assertTrue(service.notified_traffic)

    async def test_gigabyte_and_day_thresholds_alert_on_what_is_left_not_on_the_share(self):
        gb = 1024**3
        info = {"status": "active", "expire": (self.now + timedelta(days=2)).isoformat(),
                "used_traffic": 95 * gb, "data_limit": 100 * gb}  # 5 GB and 2 days left
        texts = await self.run_with_thresholds(info=info, settings={
            "user_alert_low_traffic_pct": "10", "user_alert_low_traffic_unit": "gb",
            "user_alert_low_time_pct": "3", "user_alert_low_time_unit": "day",
        })
        self.assertEqual(len(texts), 2)

    async def test_a_gigabyte_threshold_below_the_left_volume_stays_quiet_even_when_the_share_is_small(self):
        gb = 1024**3
        info = {"status": "active", "expire": (self.now + timedelta(days=60)).isoformat(),
                "used_traffic": 950 * gb, "data_limit": 1000 * gb}  # 5 % but 50 GB left
        texts = await self.run_with_thresholds(info=info, settings={
            "user_alert_low_traffic_pct": "10", "user_alert_low_traffic_unit": "gb",
            "user_alert_low_time_pct": "3", "user_alert_low_time_unit": "day",
        })
        self.assertEqual(texts, [])

    async def test_platform_customer_with_a_short_wallet_is_warned_with_every_offer(self):
        await self.session.execute(BotUser.__table__.update().where(BotUser.id == 1).values(wallet_balance=100))
        self.session.add(ServiceAddonPack(name="Pack", kind="volume", amount=5, price=100, owner_reseller_id=None, is_active=True))
        await self.session.commit()
        bot = await self.run_job()
        calls = [c for c in bot.send_message.await_args_list if c.args[0] == 1001]
        self.assertEqual(len(calls), 2)
        time_call = next(c for c in calls if "⏰" in c.args[1])
        traffic_call = next(c for c in calls if "📉" in c.args[1])
        self.assertEqual(buttons(time_call.kwargs["reply_markup"]), ["nto:svc:renew:10", TOPUP_1000, *HELP])
        self.assertIn("کیف پول برای تمدید", time_call.args[1])
        self.assertEqual(
            buttons(traffic_call.kwargs["reply_markup"]), ["nto:svc:addon:10:volume", "nto:svc:renew:10", TOPUP_1000, *HELP]
        )
        self.assertIn("کیف پول برای تمدید", traffic_call.args[1])

    async def test_a_customer_with_enough_wallet_gets_no_topup_offer(self):
        bot = await self.run_job()
        for call in (c for c in bot.send_message.await_args_list if c.args[0] == 1001):
            self.assertFalse([b for b in buttons(call.kwargs["reply_markup"]) if b.startswith("nv:w:")])
            self.assertNotIn("کیف پول برای تمدید", call.args[1])

    async def test_alerts_go_out_as_rich_messages_that_say_what_is_left(self):
        async with self.Session() as session:
            await set_setting(session, "user_alert_low_enabled", "1")
            await set_setting(session, "one_tap_renew_enabled", "1")
        clear_settings_cache()
        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=lambda token: self.info(traffic_low=True)))
        bot = AsyncMock()
        bot.id = 1
        ids = iter(range(100, 200))
        bot.send_rich_message.side_effect = lambda chat_id, **kwargs: SimpleNamespace(
            chat=SimpleNamespace(id=chat_id), message_id=next(ids)
        )
        with patch.object(jobs, "SessionLocal", self.Session), patch.object(jobs, "get_pg", return_value=pg):
            await jobs.check_expiring_services(bot)
        bot.send_message.assert_not_awaited()
        calls = [c.kwargs for c in bot.send_rich_message.await_args_list if c.kwargs["chat_id"] == 1001]
        self.assertEqual(len(calls), 2)
        for call in calls:
            (table,) = [b for b in call["rich_message"].blocks if isinstance(b, InputRichBlockTable)]
            labels = {row[0].text for row in table.cells}
            self.assertTrue({TRAFFIC_LEFT_LABEL, TIME_LEFT_LABEL} <= labels, labels)
        self.assertEqual(buttons(calls[0]["reply_markup"])[-2:], HELP)
        async with self.Session() as session:
            service = await session.get(UserService, 10)
        self.assertTrue(service.notified_expire and service.notified_traffic)

    async def test_a_shop_customer_is_not_alerted_from_the_platform_bot(self):
        bot = await self.run_job()
        self.assertEqual({c.args[0] for c in bot.send_message.await_args_list}, {1001})

    async def test_shop_alerts_use_the_shop_purse_and_the_shop_catalog(self):
        async with self.Session() as session:
            session.add_all([
                ResellerProfile(user_id=2, is_active=True, bot_token="token2"),
                ServiceAddonPack(name="Shop pack", kind="volume", amount=5, price=100, owner_reseller_id=2, is_active=True),
            ])
            await set_setting(session, "user_alert_low_enabled", "1", reseller_id=2)
            await set_setting(session, "one_tap_renew_enabled", "1", reseller_id=2)
            await session.commit()
        clear_settings_cache()
        shop_bot = text_only_bot()
        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=lambda token: self.info(traffic_low=True)))
        with patch.object(jobs, "SessionLocal", self.Session), patch.object(jobs, "get_pg", return_value=pg), \
                patch.object(jobs, "_resolve_send_bot", lambda main, rid, profiles: shop_bot if rid == 2 else None):
            await jobs.check_expiring_services(AsyncMock())
        calls = {c.args[0]: c for c in shop_bot.send_message.await_args_list}
        self.assertEqual(set(calls), {1004})
        traffic = next(c for c in shop_bot.send_message.await_args_list if "📉" in c.args[1])
        self.assertEqual(
            buttons(traffic.kwargs["reply_markup"]), ["nto:svc:addon:11:volume", "nto:svc:renew:11", TOPUP_1000, *HELP]
        )

    async def test_the_alert_of_a_service_that_cannot_be_renewed_offers_a_new_purchase(self):
        async with self.Session() as session:
            session.add(PlanCategory(id=30, name="حجمی", owner_reseller_id=None, audience="users"))
            await session.flush()
            plan = await session.get(Plan, 1)
            plan.category_id, plan.is_active = 30, False
            await session.commit()
        bot = await self.run_job()
        alerts = [c for c in bot.send_message.await_args_list if c.args[0] == 1001]
        time_alert = next(c for c in alerts if "⏰" in c.args[1])
        self.assertIn("سرویس جدید بخرید", time_alert.args[1])
        for alert in alerts:
            self.assertNotIn("nto:svc:renew:10", buttons(alert.kwargs["reply_markup"]))
            self.assertIn("nto:shop:list", buttons(alert.kwargs["reply_markup"]))

    def numbered_bot(self) -> AsyncMock:
        bot = text_only_bot()
        bot.id = 1
        ids = iter(range(100, 200))
        bot.send_message.side_effect = lambda chat_id, *a, **k: SimpleNamespace(
            chat=SimpleNamespace(id=chat_id), message_id=next(ids)
        )
        return bot

    async def run_with(self, bot):
        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=lambda token: self.info(traffic_low=True)))
        with patch.object(jobs, "SessionLocal", self.Session), patch.object(jobs, "get_pg", return_value=pg):
            await jobs.check_expiring_services(bot)

    async def test_after_a_renewal_the_next_alert_replaces_the_previous_one(self):
        async with self.Session() as session:
            await set_setting(session, "user_alert_low_enabled", "1")
            await session.commit()
        clear_settings_cache()
        bot = self.numbered_bot()
        await self.run_with(bot)
        self.assertEqual(bot.send_message.await_count, 2)
        bot.delete_message.assert_not_awaited()
        async with self.Session() as session:  # a renewal re-arms both alerts
            await session.execute(UserService.__table__.update().where(UserService.id == 10).values(
                notified_expire=False, notified_traffic=False))
            await session.commit()
        await self.run_with(bot)
        deleted = sorted(c.kwargs["message_id"] for c in bot.delete_message.await_args_list)
        self.assertEqual(deleted, [100, 101])
        self.assertTrue(all(c.kwargs["chat_id"] == 1001 for c in bot.delete_message.await_args_list))


if __name__ == "__main__":
    unittest.main()


class AlertThresholdCorrectnessTests(AlertJobTests):
    """Time share uses the plan's period, and a sent alert is armed again once it no longer applies."""

    async def set_created(self, days_ago: int) -> None:
        await self.session.execute(
            UserService.__table__.update().where(UserService.id == 10).values(created_at=self.now - timedelta(days=days_ago))
        )
        await self.session.commit()

    def time_info(self, days_left: float):
        return lambda token: {
            "status": "active", "expire": (self.now + timedelta(days=days_left)).isoformat(),
            "used_traffic": 10, "data_limit": 100,
        }

    async def run_time(self, days_left: float):
        async with self.Session() as session:
            await set_setting(session, "user_alert_low_enabled", "1")
        clear_settings_cache()
        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=self.time_info(days_left)))
        bot = text_only_bot()
        with patch.object(jobs, "SessionLocal", self.Session), patch.object(jobs, "get_pg", return_value=pg):
            await jobs.check_expiring_services(bot)
        return [c for c in bot.send_message.await_args_list if c.args[0] == 1001 and "⏰" in c.args[1]]

    async def test_a_renewed_service_is_not_alerted_early_because_of_its_old_creation_date(self):
        await self.set_created(100)  # 25 of the 30 plan days left, but 20% of the time since creation
        self.assertEqual(await self.run_time(25), [])

    async def test_a_renewed_service_is_still_alerted_when_the_plan_period_is_nearly_over(self):
        await self.set_created(100)  # 2 of 30 days left, but 2% of 102 days only counts since creation
        self.assertEqual(len(await self.run_time(4)), 1)

    async def test_a_service_without_a_plan_duration_falls_back_to_its_creation_date(self):
        await self.set_created(29)
        await self.session.execute(Plan.__table__.update().where(Plan.id == 1).values(duration_days=0))
        await self.session.commit()
        self.assertEqual(len(await self.run_time(1)), 1)


class QuotaSyncKeepsFlagsTests(AlertCase):
    """A quota change alone never clears an alert flag: only the thresholds can say it no longer applies."""

    def test_a_small_extension_and_a_slightly_bigger_limit_keep_both_flags(self):
        from app.services.bot_user_admin import sync_service_quota_cache

        svc = UserService(id=99, bot_user_id=1, pg_user_id=1, pg_username="u", notified_expire=True, notified_traffic=True,
                          quota_expire_at=self.now + timedelta(hours=10), quota_data_limit_bytes=100)
        sync_service_quota_cache(svc, info={"status": "active", "expire": int((self.now + timedelta(hours=12)).timestamp()), "data_limit": 101})
        self.assertTrue(svc.notified_expire and svc.notified_traffic)


class RearmSweepTests(AlertCase):
    async def flag(self, service_id: int, **extra):
        await self.session.execute(
            UserService.__table__.update().where(UserService.id == service_id).values(notified_expire=True, notified_traffic=True, **extra)
        )
        await self.session.commit()

    async def sweep(self, infos: dict[str, object], *, enabled=True, limit=100):
        from app.services.alert_rearm import rearm_flagged_alerts

        async def lookup(token):
            answer = infos[token]
            if isinstance(answer, BaseException):
                raise answer
            return answer

        async def thresholds(_shop):
            return (enabled, AlertThreshold(20), AlertThreshold(20))

        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=lookup))
        result = await rearm_flagged_alerts(self.session, pg, thresholds, now=self.now, limit=limit)
        await self.session.commit()
        return result

    def info(self, *, days_left: float, used: int):
        return {"status": "active", "expire": int((self.now + timedelta(days=days_left)).timestamp()), "used_traffic": used, "data_limit": 100}

    async def flags(self, service_id: int):
        row = await self.service(service_id)
        await self.session.refresh(row)
        return row.notified_expire, row.notified_traffic

    async def test_a_usage_reset_arms_the_traffic_alert_again(self):
        await self.flag(10)
        await self.sweep({"tokplat": self.info(days_left=1, used=5)})
        self.assertEqual(await self.flags(10), (True, False))

    async def test_a_panel_side_renewal_arms_the_time_alert_again(self):
        await self.flag(10)
        await self.sweep({"tokplat": self.info(days_left=28, used=95)})
        self.assertEqual(await self.flags(10), (False, True))

    async def test_a_service_still_below_the_threshold_keeps_its_flags(self):
        await self.flag(10)
        await self.sweep({"tokplat": self.info(days_left=1, used=95)})
        self.assertEqual(await self.flags(10), (True, True))

    async def test_a_service_just_above_the_threshold_stays_inside_the_margin(self):
        await self.flag(10)  # 7 of 30 days is 23%: above the 20% threshold but inside the 5-point margin
        await self.sweep({"tokplat": self.info(days_left=7, used=77)})
        self.assertEqual(await self.flags(10), (True, True))

    async def test_an_unreadable_service_and_a_shop_with_alerts_off_are_left_alone(self):
        await self.flag(10)
        await self.sweep({"tokplat": TimeoutError()})
        self.assertEqual(await self.flags(10), (True, True))
        await self.sweep({"tokplat": self.info(days_left=28, used=5)}, enabled=False)
        self.assertEqual(await self.flags(10), (True, True))

    async def test_a_two_hour_extension_of_a_nearly_finished_service_does_not_arm_it_again(self):
        await self.flag(10)
        await self.sweep({"tokplat": self.info(days_left=0.1, used=99)})
        self.assertEqual(await self.flags(10), (True, True))

    async def test_services_the_panel_keeps_failing_on_cannot_hold_up_the_others(self):
        for sid, token in ((10, "tokplat"), (11, "tokshop2"), (12, "tokshop3")):
            await self.flag(sid)
        answers = {"tokplat": TimeoutError(), "tokshop2": TimeoutError(), "tokshop3": self.info(days_left=28, used=5)}
        from app.services.alert_rearm import rearm_flagged_alerts

        async def lookup(token):
            answer = answers[token]
            if isinstance(answer, BaseException):
                raise answer
            return answer

        async def thresholds(_shop):
            return (True, AlertThreshold(20), AlertThreshold(20))

        pg = SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=lookup))
        first = await rearm_flagged_alerts(self.session, pg, thresholds, now=self.now, limit=2)
        second = await rearm_flagged_alerts(self.session, pg, thresholds, now=self.now, after_id=first.next_after_id, limit=2)
        self.assertEqual(await self.flags(12), (False, False))  # reached on the second step despite the failing rows before it
        self.assertEqual(second.next_after_id, 0)

    async def test_recently_changed_services_are_read_before_the_rotation_reaches_them(self):
        await self.flag(10, quota_synced_at=self.now - timedelta(days=5))
        await self.flag(11, quota_synced_at=self.now - timedelta(days=5))
        await self.flag(12, quota_synced_at=self.now - timedelta(minutes=5))
        seen = []

        from app.services.alert_rearm import rearm_flagged_alerts

        async def lookup(token):
            seen.append(token)
            return self.info(days_left=28, used=5)

        async def thresholds(_shop):
            return (True, AlertThreshold(20), AlertThreshold(20))

        await rearm_flagged_alerts(self.session, SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=lookup)), thresholds,
                                   now=self.now, after_id=100, limit=2)
        self.assertEqual(seen, ["tokshop3"])  # nothing left after the cursor, the recent one still goes first

    async def test_a_shop_with_alerts_off_never_takes_a_place_in_the_sweep(self):
        for sid in (10, 11, 12):
            await self.flag(sid)
        seen = []

        from app.services.alert_rearm import rearm_flagged_alerts

        async def lookup(token):
            seen.append(token)
            return self.info(days_left=28, used=5)

        async def thresholds(shop):
            return (shop == 3, AlertThreshold(20), AlertThreshold(20))

        await rearm_flagged_alerts(self.session, SimpleNamespace(list_users_by_ids=AsyncMock(return_value={"users": []}), subscription_info=AsyncMock(side_effect=lookup)), thresholds,
                                   now=self.now, limit=2)
        self.assertEqual(seen, ["tokshop3"])
