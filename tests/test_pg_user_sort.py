"""PasarGuard user lists are sorted by the panel across every user, with the sort buttons in the rich message."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.methods import EditMessageText
from aiogram.types import InlineKeyboardButton

import app.bot.handlers.admin_pg_users as handlers
from app.bot.pg_users_list_screen import PgUsersPage, page_callback, parse_page_callback, pg_users_screen
from app.services.bot_pg_user_authz import BotPgUserGate, list_scoped_pg_users
from app.services.pasarguard import PasarGuardError
from app.services.pg_user_sort import (
    DEFAULT_SORT,
    SORT_EXPIRY,
    SORT_NAME,
    SORT_USAGE,
    get_sorted_users,
    panel_sort_params,
    parse_pg_user_sort,
)

OWNER = {"role": "admin", "pg_is_owner": True}
BACK = InlineKeyboardButton(text="بازگشت", callback_data="adm:pg")


def rich_buttons(rich) -> list[dict]:
    return [b for block in rich.model_dump(exclude_none=True)["blocks"] if "buttons" in block for b in block["buttons"]]


def listed(**extra) -> PgUsersPage:
    values = {"page": 0, "page_size": 10, "count_on_page": 1, "total": 25, "query": None, "sort": DEFAULT_SORT}
    return PgUsersPage(**{**values, **extra})


class PanelSortTests(unittest.IsolatedAsyncioTestCase):
    def test_each_order_maps_to_the_panels_sort_field(self) -> None:
        self.assertEqual(panel_sort_params(DEFAULT_SORT), {"sort": "-created_at"})
        self.assertEqual(panel_sort_params(SORT_EXPIRY), {"sort": "expire", "status": "active"})
        self.assertEqual(panel_sort_params(SORT_USAGE), {"sort": "-used_traffic"})
        self.assertEqual(panel_sort_params(SORT_NAME), {"sort": "username"})

    def test_unknown_codes_open_the_default(self) -> None:
        for raw in (None, "", "x", "-expire", "u;drop"):
            self.assertEqual(parse_pg_user_sort(raw), DEFAULT_SORT, raw)

    async def test_the_sort_is_sent_with_the_page(self) -> None:
        pg = MagicMock(get_users=AsyncMock(return_value={"users": [], "total": 0}))
        await get_sorted_users(pg, {"offset": 20, "limit": 10}, SORT_USAGE)
        pg.get_users.assert_awaited_once_with(offset=20, limit=10, sort="-used_traffic")

    async def test_an_older_panel_that_refuses_the_sort_is_read_unsorted(self) -> None:
        pg = MagicMock(get_users=AsyncMock(side_effect=[PasarGuardError("bad", 422, "{}"), {"users": []}]))
        await get_sorted_users(pg, {"offset": 0, "limit": 10}, SORT_EXPIRY)
        self.assertEqual(pg.get_users.await_args_list[1].kwargs, {"offset": 0, "limit": 10})

    async def test_any_other_panel_failure_is_not_retried(self) -> None:
        pg = MagicMock(get_users=AsyncMock(side_effect=PasarGuardError("down", 502, "")))
        with self.assertRaises(PasarGuardError):
            await get_sorted_users(pg, {"offset": 0, "limit": 10}, SORT_NAME)
        pg.get_users.assert_awaited_once()

    async def test_the_scoped_list_asks_the_panel_for_the_chosen_order(self) -> None:
        pg = MagicMock(get_users=AsyncMock(return_value={"users": [{"id": 1, "username": "a"}], "total": 1}))
        gate = BotPgUserGate(allowed=True, reason="", user_message="", staff=OWNER, pg_client=pg)
        users, total = await list_scoped_pg_users(gate, page=1, username="ab", page_size=10, sort=SORT_NAME)
        pg.get_users.assert_awaited_once_with(offset=10, limit=10, username="ab", sort="username")
        self.assertEqual((len(users), total), (1, 1))


class ScreenTests(unittest.TestCase):
    def test_callbacks_keep_older_buttons_working_and_fit_telegram(self) -> None:
        self.assertEqual(page_callback(3, DEFAULT_SORT), "adm:pg:users:p:3")
        self.assertEqual(page_callback(3, SORT_USAGE), "adm:pg:users:p:3:u")
        self.assertEqual(parse_page_callback("adm:pg:users:p:3"), (3, DEFAULT_SORT))
        self.assertEqual(parse_page_callback("adm:pg:users:p:3:u"), (3, SORT_USAGE))
        self.assertEqual(parse_page_callback("adm:pg:users:p:3:z"), (3, DEFAULT_SORT))
        for bad in ("adm:pg:users:p:", "adm:pg:users:p:-1", "adm:pg:users:p:1:uu", "adm:pg:users:p:9999999"):
            self.assertIsNone(parse_page_callback(bad), bad)
        self.assertLessEqual(len(page_callback(999_999, SORT_EXPIRY).encode()), 64)

    def test_sort_buttons_sit_in_the_rich_message_and_the_pager_keeps_the_order(self) -> None:
        screen = pg_users_screen(listed(page=1, sort=SORT_USAGE), [], back=BACK)
        tabs = rich_buttons(screen.rich)
        self.assertEqual([t["callback_data"] for t in tabs],
                         ["adm:pg:users:p:0", "adm:pg:users:p:0:e", "adm:pg:users:p:0:u", "adm:pg:users:p:0:a"])
        self.assertEqual(tabs[2].get("style"), "primary")
        keyboard = [b.callback_data for row in screen.markup.inline_keyboard for b in row]
        self.assertEqual(keyboard, ["adm:pg:users:p:0:u", "adm:pg:users:p:2:u", "adm:pg"])
        self.assertEqual(screen.text_markup.inline_keyboard[1][0].text, "✓ بیشترین مصرف")
        EditMessageText(chat_id=1, message_id=2, rich_message=screen.rich, reply_markup=screen.markup)

    def test_a_typed_search_is_escaped_in_the_text_and_plain_in_the_rich_message(self) -> None:
        screen = pg_users_screen(listed(query="<b>x</b>"), [], back=BACK)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", screen.text)
        self.assertNotIn("<b>x</b>", screen.text)
        self.assertIn("جستجو: <b>x</b>", str(screen.rich.model_dump()))


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_page_opens_in_the_tapped_order_and_remembers_it(self) -> None:
        callback = MagicMock(data="adm:pg:users:p:2:u", answer=AsyncMock(), message=MagicMock())
        state = MagicMock(get_data=AsyncMock(return_value={"pg_list_q": None}), update_data=AsyncMock())
        gate = MagicMock(allowed=True)
        with (
            patch.object(handlers, "_pg_user_gate", AsyncMock(return_value=gate)),
            patch.object(handlers, "_render_users_list", AsyncMock()) as render,
        ):
            await handlers.pg_users_page(callback, state, MagicMock())
        self.assertEqual((render.await_args.kwargs["page"], render.await_args.kwargs["sort"]), (2, SORT_USAGE))
        state.update_data.assert_awaited_once_with(pg_list_page=2, pg_list_sort=SORT_USAGE)

    async def test_without_list_permission_nothing_is_read(self) -> None:
        callback = MagicMock(data="adm:pg:users:p:0:a", answer=AsyncMock(), message=MagicMock())
        with (
            patch.object(handlers, "_pg_user_gate", AsyncMock(return_value=MagicMock(allowed=False))),
            patch.object(handlers, "_render_users_list", AsyncMock()) as render,
        ):
            await handlers.pg_users_page(callback, MagicMock(), MagicMock())
        render.assert_not_awaited()

    async def test_the_list_is_shown_rich_with_the_panel_page(self) -> None:
        pg = MagicMock(get_users=AsyncMock(return_value={"users": [{"id": 7, "username": "ali"}], "total": 1}))
        gate = BotPgUserGate(allowed=True, reason="", user_message="", staff=OWNER, pg_client=pg)
        with patch.object(handlers, "safe_edit_text", AsyncMock()) as edit:
            await handlers._render_users_list(MagicMock(), page=0, gate=gate, sort=SORT_EXPIRY)
        kwargs = edit.await_args.kwargs
        self.assertEqual(rich_buttons(kwargs["rich_message"])[1].get("style"), "primary")
        self.assertIn("adm:pg:u:7", [b.callback_data for row in kwargs["reply_markup"].inline_keyboard for b in row])
        self.assertEqual(pg.get_users.await_args.kwargs["status"], "active")


if __name__ == "__main__":
    unittest.main()
