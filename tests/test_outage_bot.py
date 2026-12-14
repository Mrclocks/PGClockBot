"""Outage report form in the bot: steps, skipping, a fresh form each time, submit, and the staff alert buttons."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery
from sqlalchemy import func, select

from app.bot.handlers import outage_report as handlers
from app.bot.handlers import outage_review
from app.bot.nav_inline import support_hub_keyboard
from app.bot.outage_report_view import CATEGORIES, CONFIGS, OPERATORS, PROVINCE, SUMMARY, ReportFlow
from app.db.models import BotUser, OutageIncident, OutageReport
from app.services.outage_options import CategoryOption, ConfigOption, OutageOptions, OutageOptionsError
from app.services.outage_settings import ENABLED_KEY, THRESHOLD_KEY
from app.services.users import clear_settings_cache, set_settings_bulk
from tests.postgres_support import PostgresTestCase, add_shop_users

CHAT = 700
SHOP = 41
OPTIONS = OutageOptions(
    categories=(CategoryOption("اقتصادی", (0,)), CategoryOption("ویژه", (0, 1))),
    configs=(ConfigOption("🇩🇪 آلمان", (7, 8)), ConfigOption("<b>هلند</b>", (9,))),
)
ONE = OutageOptions(categories=(CategoryOption("اقتصادی", (0,)),), configs=(ConfigOption("آلمان", (7,)),))


def _callback(data: str) -> MagicMock:
    callback = MagicMock(spec=CallbackQuery)
    callback.data = data
    callback.answer = AsyncMock()
    callback.bot = AsyncMock()
    callback.message = MagicMock(message_id=10, chat=MagicMock(id=CHAT))
    callback.message.edit_text = AsyncMock()
    return callback


def _shown(callback: MagicMock) -> str:
    """What the edit put on screen: the rich layout when one was sent, else the text."""
    call = callback.message.edit_text.await_args
    if call.kwargs.get("rich_message") is not None:
        return call.kwargs["rich_message"].model_dump_json()
    return call.args[0] if call.args else call.kwargs["text"]


def _buttons(callback: MagicMock) -> list[tuple[str, str]]:
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


class FlowTests(PostgresTestCase):
    create_tables = False

    def test_single_answers_are_skipped_but_operator_and_province_are_always_asked(self) -> None:
        flow = ReportFlow.start(ONE)
        self.assertEqual((flow.picked_categories, flow.picked_configs), ([0], [0]))
        self.assertEqual((flow.operators, flow.province), ([], ""))
        self.assertEqual(flow.steps(), [OPERATORS, PROVINCE])
        self.assertEqual(flow.previous_step(SUMMARY), PROVINCE)

    def test_every_step_is_shown_when_there_is_a_choice(self) -> None:
        self.assertEqual(ReportFlow.start(OPTIONS).steps(), [CATEGORIES, CONFIGS, OPERATORS, PROVINCE])

    def test_dropping_a_category_drops_its_configs(self) -> None:
        flow = ReportFlow.start(OPTIONS)
        flow.toggle(CATEGORIES, 1)
        flow.toggle_all(CONFIGS, [0, 1])
        self.assertTrue(flow.is_bulk())
        flow.toggle(CATEGORIES, 1)
        self.assertEqual(flow.picked_configs, [])
        flow.toggle(CATEGORIES, 0)
        self.assertEqual(flow.picked_configs, [0])
        self.assertEqual(flow.chosen_hosts(), {7: "🇩🇪 آلمان", 8: "🇩🇪 آلمان"})

    def test_broken_state_is_not_loaded(self) -> None:
        self.assertIsNone(ReportFlow.load({"bogus": 1}))
        self.assertIsNone(ReportFlow.load("x"))


class BotCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP)
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        async with self.Session() as session:
            for shop in (0, SHOP):
                await set_settings_bulk(session, {ENABLED_KEY: "1", THRESHOLD_KEY: "1"}, reseller_id=shop)
            session.add(BotUser(id=701, telegram_id=990701, referral_code="c701", reseller_id=SHOP))
            await session.commit()
            self.user = await session.get(BotUser, 701)
        clear_settings_cache()
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=77, chat_id=CHAT, user_id=CHAT))
        self.options = OPTIONS
        patcher = patch.object(handlers, "customer_outage_options", AsyncMock(side_effect=lambda *a, **k: self.options))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def tap(self, data: str) -> MagicMock:
        callback = _callback(data)
        async with self.Session() as session:
            if data == "otg:s":
                await handlers.outage_start(callback, session, self.state, self.user, reseller_owner_id=SHOP)
            elif data == "otg:send":
                await handlers.outage_send(callback, session, self.state, self.user, reseller_owner_id=SHOP)
            else:
                kind = data.split(":")[1]
                handler = {"t": handlers.outage_toggle, "a": handlers.outage_toggle_all,
                           "n": handlers.outage_next, "b": handlers.outage_back}[kind]
                await handler(callback, session, self.state)
        return callback

    async def reports(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(OutageReport)))


class FormTests(BotCase):
    async def test_full_form_edits_one_message_and_stores_the_report(self) -> None:
        start = await self.tap("otg:s")
        self.assertIn("مرحله ۱ از ۴", _shown(start))
        self.assertEqual([data for _t, data in _buttons(start)[-2:]], ["nv:s:home", "otg:n:c"])
        await self.tap("otg:t:c:1")
        hosts = await self.tap("otg:n:c")
        self.assertIn("مرحله ۲ از ۴", _shown(hosts))
        self.assertIn(("⬜️ <b>هلند</b>", "otg:t:h:1"), _buttons(hosts))
        await self.tap("otg:a:h")
        await self.tap("otg:n:h")
        await self.tap("otg:t:o:0")
        await self.tap("otg:n:o")
        summary = await self.tap("otg:t:p:7")
        self.assertIn("همهٔ کانفیگ‌ها", _shown(summary))
        self.assertIn("تهران", _shown(summary))
        done = await self.tap("otg:send")
        self.assertIn("گزارش شما ثبت شد", _shown(done))
        self.assertEqual(await self.reports(), 3)
        again = await self.tap("otg:s")
        self.assertIn("مرحله ۱ از ۴", _shown(again))

    async def test_a_new_report_starts_with_nothing_chosen(self) -> None:
        self.options = ONE
        for data in ("otg:s", "otg:t:o:0", "otg:n:o", "otg:t:p:0", "otg:send"):
            await self.tap(data)
        again = await self.tap("otg:s")
        self.assertIn("مرحله ۱ از ۲", _shown(again))
        self.assertTrue(all(not text.startswith("✅ ") for text, _data in _buttons(again)[1:-2]))
        refused = await self.tap("otg:n:o")
        refused.answer.assert_awaited_with(handlers.EMPTY_PICK, show_alert=True)

    async def test_next_without_a_choice_is_refused(self) -> None:
        await self.tap("otg:s")
        callback = await self.tap("otg:n:c")
        callback.answer.assert_awaited_with(handlers.EMPTY_PICK, show_alert=True)
        callback.message.edit_text.assert_not_awaited()

    async def test_index_outside_the_choices_is_refused(self) -> None:
        await self.tap("otg:s")
        callback = await self.tap("otg:t:c:99")
        callback.message.edit_text.assert_not_awaited()

    async def test_expired_form_says_so(self) -> None:
        callback = await self.tap("otg:t:c:0")
        callback.answer.assert_awaited_with(handlers.FORM_EXPIRED, show_alert=True)

    async def test_not_a_buyer_gets_an_alert(self) -> None:
        handlers.customer_outage_options.side_effect = OutageOptionsError("فقط خریداران")
        callback = await self.tap("otg:s")
        callback.answer.assert_awaited_with("فقط خریداران", show_alert=True)

    async def test_changed_configs_are_refused_at_submit(self) -> None:
        self.options = ONE
        await self.tap("otg:s")
        await self.tap("otg:t:o:0")
        await self.tap("otg:n:o")
        await self.tap("otg:t:p:0")
        self.options = OutageOptions(categories=(CategoryOption("x", (0,)),), configs=(ConfigOption("دیگر", (99,)),))
        callback = await self.tap("otg:send")
        callback.answer.assert_awaited_with(handlers.CHANGED, show_alert=True)
        self.assertEqual(await self.reports(), 0)

    def test_support_menu_shows_the_button_only_when_enabled(self) -> None:
        on = [b.callback_data for row in support_hub_keyboard({ENABLED_KEY: "1"}).inline_keyboard for b in row]
        off = [b.callback_data for row in support_hub_keyboard({ENABLED_KEY: "0"}).inline_keyboard for b in row]
        self.assertIn("otg:s", on)
        self.assertNotIn("otg:s", off)


class ReviewTests(BotCase):
    async def alert_tap(self, data: str, *, allowed: bool, scope: int | None) -> MagicMock:
        callback = _callback(data)
        with patch.object(outage_review, "review_scope", AsyncMock(return_value=(allowed, scope))):
            async with self.Session() as session:
                await outage_review.outage_alert_action(callback, session, self.user)
        return callback

    async def incident(self, scope: int | None) -> OutageIncident:
        self.options = ONE
        await self.tap("otg:s")
        await self.tap("otg:t:o:0")
        await self.tap("otg:n:o")
        await self.tap("otg:t:p:0")
        await self.tap("otg:send")
        async with self.Session() as session:
            rows = list(await session.scalars(select(OutageIncident)))
        return next(row for row in rows if row.reseller_id == scope)

    async def test_staff_without_permission_cannot_act(self) -> None:
        incident = await self.incident(SHOP)
        callback = await self.alert_tap(f"oga:x:{incident.id}", allowed=False, scope=SHOP)
        callback.message.edit_text.assert_not_awaited()

    async def test_resolve_redraws_the_alert_without_the_resolve_button(self) -> None:
        incident = await self.incident(SHOP)
        callback = await self.alert_tap(f"oga:x:{incident.id}", allowed=True, scope=SHOP)
        self.assertIn("رفع شد", _shown(callback))
        self.assertNotIn(f"oga:x:{incident.id}", [data for _text, data in _buttons(callback)])
        again = await self.alert_tap(f"oga:x:{incident.id}", allowed=True, scope=SHOP)
        again.message.edit_text.assert_not_awaited()

    async def test_another_shops_incident_reads_as_not_found(self) -> None:
        incident = await self.incident(SHOP)
        callback = await self.alert_tap(f"oga:r:{incident.id}", allowed=True, scope=99)
        callback.message.edit_text.assert_not_awaited()
