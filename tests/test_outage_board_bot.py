"""«🚨 گزارش قطعی» in the admin bot: the board with counts below the alert threshold, and «رفع شد»."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery
from sqlalchemy import select

from app.bot.handlers import outage_board
from app.bot.admin_menu import admin_support_hub_keyboard
from app.bot.admin_menu_entries import SupportExtras
from app.bot.pg_hub import FULL_ACCESS, pg_hub_keyboard
from app.bot.outage_board_entries import OUTAGE_BOARD_CALLBACK
from app.db.models import BotUser, OutageIncident
from app.services.outage_reports import (
    STATUS_RESOLVED,
    ReportDraft,
    count_open_incidents,
    scope_policy,
    submit_report,
)
from app.services.outage_settings import ENABLED_KEY, THRESHOLD_KEY
from app.services.users import clear_settings_cache, set_settings_bulk
from tests.postgres_support import PostgresTestCase, add_shop_users

SHOP = 41
OTHER_SHOP = 42
HOST_ID = 7


def _callback(data: str) -> MagicMock:
    callback = MagicMock(spec=CallbackQuery)
    callback.data = data
    callback.answer = AsyncMock()
    callback.message = MagicMock(message_id=10, chat=MagicMock(id=700))
    callback.message.edit_text = AsyncMock()
    return callback


def _shown(callback: MagicMock) -> str:
    """What the edit put on screen: the rich layout when one was sent, else the text."""
    call = callback.message.edit_text.await_args
    if call.kwargs.get("rich_message") is not None:
        return call.kwargs["rich_message"].model_dump_json()
    return call.args[0] if call.args else call.kwargs["text"]


def _callbacks(callback: MagicMock) -> list[str]:
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    return [b.callback_data for row in markup.inline_keyboard for b in row]


class OutageBoardTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        async with self.Session() as session:
            for shop in (0, SHOP):
                await set_settings_bulk(session, {ENABLED_KEY: "1", THRESHOLD_KEY: "20"}, reseller_id=shop)
            session.add(BotUser(id=701, telegram_id=990701, referral_code="c701", reseller_id=SHOP))
            await session.commit()
        clear_settings_cache()
        async with self.Session() as session:
            policy = await scope_policy(session, SHOP)
            draft = ReportDraft(
                hosts={HOST_ID: "<b>آلمان</b>"},
                operators=(policy.operators[0].key,),
                province=policy.provinces[0].key,
            )
            await submit_report(session, user_id=701, shop_id=SHOP, draft=draft)
            self.platform_incident = await session.scalar(
                select(OutageIncident).where(OutageIncident.reseller_id.is_(None))
            )

    async def tap(self, data: str, *, allowed: bool = True, scope: int | None = None) -> MagicMock:
        callback = _callback(data)
        with patch.object(outage_board, "review_scope", AsyncMock(return_value=(allowed, scope))):
            async with self.Session() as session:
                user = await session.get(BotUser, 701)
                handler = outage_board.outage_board if data == OUTAGE_BOARD_CALLBACK else outage_board.outage_board_incident
                await handler(callback, session, user)
        return callback

    async def test_open_incidents_are_counted_per_scope_below_the_threshold(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await count_open_incidents(session, None), 1)
            self.assertEqual(await count_open_incidents(session, SHOP), 1)
            self.assertEqual(await count_open_incidents(session, OTHER_SHOP), 0)

    async def test_board_is_a_rich_table_with_the_name_as_plain_text(self) -> None:
        callback = await self.tap(OUTAGE_BOARD_CALLBACK)
        rich = callback.message.edit_text.await_args.kwargs["rich_message"]
        (table,) = [b for b in rich.model_dump(mode="json", exclude_none=True)["blocks"] if b["type"] == "table"]
        row = [cell["text"] if isinstance(cell["text"], str) else cell["text"]["text"] for cell in table["cells"][1]]
        self.assertEqual(row[0], "🔴 <b>آلمان</b>")
        self.assertEqual(row[1], "۱")
        self.assertEqual(row[3], "زیر آستانه")
        self.assertIn(f"ogb:v:{self.platform_incident.id}", _callbacks(callback))

    async def test_board_lists_an_incident_under_the_threshold_with_its_count(self) -> None:
        callback = _callback(OUTAGE_BOARD_CALLBACK)
        refused = TelegramBadRequest(method=MagicMock(), message="Bad Request: rich messages are not supported")
        callback.message.edit_text.side_effect = [refused, None]
        with patch.object(outage_board, "review_scope", AsyncMock(return_value=(True, None))):
            async with self.Session() as session:
                await outage_board.outage_board(callback, session, await session.get(BotUser, 701))
        text = _shown(callback)
        self.assertIn("۱ مشتری", text)
        self.assertIn("زیر آستانهٔ اعلان", text)
        self.assertIn("&lt;b&gt;آلمان&lt;/b&gt;", text)
        self.assertNotIn("<b>آلمان</b>", text)
        self.assertIn(f"ogb:v:{self.platform_incident.id}", _callbacks(callback))

    async def test_resolve_marks_it_fixed_once(self) -> None:
        incident_id = self.platform_incident.id
        callback = await self.tap(f"ogb:x:{incident_id}")
        self.assertIn("رفع شد", _shown(callback))
        self.assertNotIn(f"ogb:x:{incident_id}", _callbacks(callback))
        async with self.Session() as session:
            self.assertEqual((await session.get(OutageIncident, incident_id)).status, STATUS_RESOLVED)
            self.assertEqual(await count_open_incidents(session, None), 0)
        again = await self.tap(f"ogb:x:{incident_id}")
        again.message.edit_text.assert_not_awaited()

    async def test_staff_without_permission_see_nothing(self) -> None:
        board = await self.tap(OUTAGE_BOARD_CALLBACK, allowed=False)
        board.message.edit_text.assert_not_awaited()
        resolve = await self.tap(f"ogb:x:{self.platform_incident.id}", allowed=False)
        resolve.message.edit_text.assert_not_awaited()
        async with self.Session() as session:
            self.assertEqual(await count_open_incidents(session, None), 1)

    async def test_another_shop_cannot_open_or_resolve_the_incident(self) -> None:
        for action in ("v", "x"):
            callback = await self.tap(f"ogb:{action}:{self.platform_incident.id}", scope=OTHER_SHOP)
            callback.message.edit_text.assert_not_awaited()
        async with self.Session() as session:
            self.assertEqual(await count_open_incidents(session, None), 1)


class SupportHubButtonTests(PostgresTestCase):
    create_tables = False

    def _entry(self, markup) -> list[str]:
        return [b.text for row in markup.inline_keyboard for b in row if b.callback_data == OUTAGE_BOARD_CALLBACK]

    def test_button_carries_the_open_count(self) -> None:
        (label,) = self._entry(admin_support_hub_keyboard({}, extras=SupportExtras(open_outages=2)))
        self.assertIn("(۲)", label)

    def test_button_shows_without_a_count_while_reports_are_on(self) -> None:
        (label,) = self._entry(admin_support_hub_keyboard({}, extras=SupportExtras(show_outages=True)))
        self.assertNotIn("(", label)

    def test_button_is_hidden_when_reports_are_off_and_nothing_is_open(self) -> None:
        self.assertEqual(self._entry(admin_support_hub_keyboard({}, extras=SupportExtras())), [])

    def test_the_server_screen_no_longer_carries_the_board(self) -> None:
        self.assertEqual(self._entry(pg_hub_keyboard({}, FULL_ACCESS, is_owner=True)), [])
