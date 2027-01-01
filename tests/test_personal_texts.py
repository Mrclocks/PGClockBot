"""Variables of staff messages, delivery texts and general texts, filled for the person who reads them."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import event, select

from app.db.models import BotUser, BroadcastLog, ResellerSetting, TicketMessage, UserService
from app.services.broadcast_queue import STATUS_QUEUED
from app.services.broadcast_test_send import build_test_message
from app.services.campaigns import create_campaign, process_campaign
from app.services.customer_support import support_overview
from app.services.delivery import _purchase_success_html, _service_values
from app.services.message_html import html_visible_text
from app.services.message_variables import template_variable_specs
from app.services.personal_texts import general_plain_text, general_text, personal_bodies
from app.services.telegram_html import normalize_telegram_html
from app.services.ticket_rules import ticket_rules
from app.services.users_quick import bulk_staff_dm
from tests.test_group_message_tags import TagCase
from tests.test_shop_broadcast import SHOP_A, SHOP_B

GIB = 1024**3
NOW = datetime.now(timezone.utc)
ALL_FIELDS = "{user_name}|{shop_title}|{service_name}|{days_left}|{traffic_left}"


def service(user_id: int, name: str, *, shop_id: int | None = SHOP_A, days: float | None = None, **extra) -> UserService:
    return UserService(
        bot_user_id=user_id, shop_id=shop_id, pg_username=name, quota_synced_at=NOW,
        quota_expire_at=NOW + timedelta(days=days) if days is not None else None, **extra,
    )


class PersonalCase(TagCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.customer = await self.session.get(BotUser, 3)
        self.customer.full_name = '<b>علی</b> & "x"'
        self.session.add(ResellerSetting(reseller_user_id=SHOP_A, key="shop_title", value="فروشگاه الف"))
        await self.session.commit()

    async def fill(self, body: str, *, shop_id: int | None = SHOP_A, limit: int = 4096) -> str:
        return (await personal_bodies(self.session, body, [3], shop_id=shop_id, limit=limit))[3]

    async def add(self, *services: UserService) -> None:
        self.session.add_all(services)
        await self.session.commit()


class RecipientValueTests(PersonalCase):
    async def test_the_service_that_ends_first_is_named(self) -> None:
        await self.add(
            service(3, "ended", days=-2), service(3, "later", days=20), service(3, "unlimited"),
            service(3, "cancelled", days=1, is_cancelled=True),
            service(3, "soon", days=2.5, quota_data_limit_bytes=10 * GIB, activity_used_bytes=4 * GIB),
        )
        self.assertEqual(
            await self.fill(ALL_FIELDS), "&lt;b&gt;علی&lt;/b&gt; &amp; &quot;x&quot;|فروشگاه الف|soon|۳|۶ گیگ"
        )

    async def test_an_ended_service_is_named_only_when_it_is_the_last(self) -> None:
        await self.add(service(3, "old", days=-30), service(3, "recent", days=-2))
        self.assertEqual(await self.fill("{service_name} {days_left}"), "recent ۰")

    async def test_another_shops_service_is_never_named(self) -> None:
        await self.add(service(3, "secret", shop_id=SHOP_B, days=1), service(3, "platform", shop_id=None, days=1))
        self.assertEqual(await self.fill("{service_name} {days_left} {traffic_left}"), "سرویس شما — —")
        self.assertEqual(await self.fill("{service_name}", shop_id=None), "platform")

    async def test_a_service_without_a_cap_or_end_is_unlimited_and_an_unread_one_unknown(self) -> None:
        await self.add(service(3, "free"))
        self.assertEqual(await self.fill("{days_left}|{traffic_left}"), "نامحدود|نامحدود")
        row = await self.session.scalar(select(UserService))
        row.quota_synced_at = None
        await self.session.commit()
        self.assertEqual(await self.fill("{days_left}|{traffic_left}"), "—|—")

    async def test_a_value_cannot_leave_the_address_of_a_link(self) -> None:
        self.customer.full_name = 'a" onclick="x'
        await self.session.commit()
        filled = await self.fill('<a href="https://e.example/{user_name}">x</a>')
        self.assertEqual(filled.count('"'), 2)

    async def test_a_text_that_grows_past_the_limit_is_cut_with_its_tags_closed(self) -> None:
        self.customer.full_name = "ن" * 200
        await self.session.commit()
        filled = await self.fill("<b>{user_name}{user_name}</b>", limit=100)
        self.assertEqual(normalize_telegram_html(filled), filled)
        self.assertLessEqual(len(html_visible_text(filled)), 100)

    async def test_values_of_many_people_come_from_a_fixed_number_of_queries(self) -> None:
        async def queries(people: list[int]) -> int:
            seen: list[str] = []
            engine = self.session.bind.sync_engine

            def note(_conn, _cur, statement, *_rest) -> None:
                seen.append(statement)

            event.listen(engine, "before_cursor_execute", note)
            try:
                await personal_bodies(self.session, ALL_FIELDS, people, shop_id=SHOP_A, limit=4096)
            finally:
                event.remove(engine, "before_cursor_execute", note)
            return len(seen)

        await queries([3])
        self.assertEqual(await queries([3]), await queries([3, 4, 5, 6]))


class SentMessageTests(PersonalCase):
    async def test_each_recipient_of_a_group_message_reads_their_own_name(self) -> None:
        log = await self.queue("<b>{user_name}</b> {nope}")
        await self.run_all(log.id)
        self.assertIn("<b>&lt;b&gt;علی&lt;/b&gt; &amp; &quot;x&quot;</b> {nope}", self.bot.bodies)
        self.assertGreater(len(set(self.bot.bodies)), 1)
        self.assertFalse([body for body in self.bot.bodies if "{user_name}" in body])

    async def test_a_message_queued_before_variables_worked_is_sent_as_typed(self) -> None:
        old = BroadcastLog(shop_id=SHOP_A, audience="all", text="{user_name}", total=3, status=STATUS_QUEUED)
        await self.add(old)
        await self.run_all(old.id)
        self.assertEqual(set(self.bot.bodies), {"{user_name}"})

    async def test_a_campaign_is_filled(self) -> None:
        campaign = await create_campaign(
            self.session, shop_id=SHOP_A, audience="all", days=7, text="{user_name} {shop_title}", actor="s"
        )
        campaign.status = "running"
        await self.session.commit()
        bot = AsyncMock()
        bot.send_message.return_value = SimpleNamespace(message_id=1)
        await process_campaign(self.session, campaign.id, bot, delay=0)
        bodies = [call.args[1] for call in bot.send_message.await_args_list]
        self.assertTrue(bodies)
        self.assertTrue(all(body.endswith(" فروشگاه الف") and "{" not in body for body in bodies))

    async def test_the_ticket_keeps_what_the_customer_read(self) -> None:
        sender = AsyncMock()
        with (
            patch("app.services.reseller_bots.open_notify_bot_for_user", AsyncMock(return_value=(sender, False))),
            patch("app.services.users_quick._BULK_SEND_DELAY", 0),
        ):
            await bulk_staff_dm(self.session, [self.customer], "<b>{user_name}</b>", shop_id=SHOP_A)
        self.assertEqual((await self.session.scalar(select(TicketMessage))).body, '<b>علی</b> & "x"')
        self.assertIn("&lt;b&gt;علی", sender.send_message.await_args.args[1])

    async def test_a_test_send_shows_sample_values_and_no_customer(self) -> None:
        message = await build_test_message(self.session, shop_id=SHOP_A, text="{user_name} {days_left}", buttons=None)
        self.assertEqual(message.body, "علی ۳")


class GeneralTextTests(unittest.TestCase):
    UI = {"shop_title": "<b>فروشگاه</b>", "support_text": "<b>{user_name}</b> به {shop_title} خوش آمدید"}

    def test_the_reader_and_the_shop_are_named_and_escaped(self) -> None:
        text, options = general_text(self.UI, self.UI["support_text"], SimpleNamespace(full_name="<i>علی"))
        self.assertEqual(text, "<b>&lt;i&gt;علی</b> به فروشگاه خوش آمدید")
        self.assertEqual(options.get("parse_mode", "HTML"), "HTML")

    def test_plain_screens_show_the_same_words(self) -> None:
        self.assertEqual(general_plain_text(self.UI, self.UI["support_text"], None), "دوست عزیز به فروشگاه خوش آمدید")
        overview = support_overview(self.UI, ticket_rules({}), reader=SimpleNamespace(full_name="<i>علی"))
        self.assertEqual(overview["text"], "<i>علی به فروشگاه خوش آمدید")

    def test_the_editor_offers_the_same_variables(self) -> None:
        def offered(field: str) -> set[str]:
            return {name for name, title in template_variable_specs("shop")[field].items() if title}

        self.assertEqual(offered("support_text"), {"user_name", "shop_title"})
        self.assertEqual(
            offered("staff_message"), {"user_name", "shop_title", "service_name", "days_left", "traffic_left"}
        )


class DeliveryValueTests(unittest.TestCase):
    TEXT = {"purchase_success_text": "{service_name}|{volume}|{amount}|{expire_date}"}

    def values(self, info: dict | None, **order) -> dict[str, str]:
        bought = SimpleNamespace(id=7, amount=120_000, plan=None, **order)
        return _service_values(bought, [SimpleNamespace(id=1, pg_username="ali_1")], info)

    def filled(self, info: dict | None) -> str:
        bought = SimpleNamespace(id=7, amount=120_000, plan=None, note=None, quantity=1)
        return _purchase_success_html(self.TEXT, bought, url="u", values=self.values(info))

    def test_the_success_text_describes_the_service(self) -> None:
        info = {"data_limit": 50 * GIB, "expire": datetime(2027, 3, 21, 12, tzinfo=timezone.utc), "status": "active"}
        name, volume, amount, expires = self.filled(info).split("|")
        self.assertEqual((name, volume), ("ali_1", "۵۰ گیگ"))
        self.assertIn("۱۲۰", amount)
        self.assertEqual(expires, "۱۴۰۶/۱/۱")

    def test_no_placeholder_is_left_when_the_panel_does_not_answer(self) -> None:
        for info in (None, {"error": "timeout"}):
            self.assertNotIn("{", self.filled(info))

    def test_an_unlimited_service_says_so(self) -> None:
        self.assertEqual(self.values({"data_limit": 0, "expire": None, "status": "active"})["expire_date"], "نامحدود")


if __name__ == "__main__":
    unittest.main()
