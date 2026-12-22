"""Settings inline buttons must work inside owner-gated reply navigation.

Entry to Settings is checked on the reply keyboard. Re-running the Owner
Principal gate on every ``adm:st:*`` inline callback (or SettingsStates FSM
message) falsely denied the real operator with «دسترسی مالک سیستم لازم است».
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import AsyncSession

from aiogram.dispatcher.event.handler import CallableObject

from app.bot import _RequireBotOwnerPrincipal
from app.bot.auth import OWNER_REQUIRED_MESSAGE, bot_admin_settings_in_flow
from app.bot.handlers.admin_settings import settings_hub, support_add_start
from app.services import bot_feedback_texts as feedback


def _state(*, level: str = "admin_settings", fsm: str | None = None):
    st = AsyncMock()

    async def get_data():
        return {"_kb_nav": level, "_kb_stack": []}

    st.get_data = AsyncMock(side_effect=get_data)
    st.get_state = AsyncMock(return_value=fsm)
    return st


def _cb(data: str = "adm:st:hub"):
    cb = AsyncMock()
    cb.data = data
    cb.message = AsyncMock()
    cb.message.edit_text = AsyncMock()
    cb.message.answer = AsyncMock()
    cb.answer = AsyncMock()
    return cb


OPERATOR = SimpleNamespace(role="admin", telegram_id=42)


class InlineSettingsFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch("app.config.get_settings", return_value=SimpleNamespace(admin_ids={42}))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_an_operator_removed_while_in_settings_is_refused_at_the_next_step(self):
        async def nxt(event, data):
            raise AssertionError("must not run")

        removed = SimpleNamespace(role="admin", telegram_id=43)  # the row still says admin
        for user in (removed, None):
            cb = _cb("adm:st:sup:add")
            await _RequireBotOwnerPrincipal()(
                nxt, cb, {"session": None, "db_user": user, "state": _state(level="admin_settings"), "is_reseller_bot": False}
            )
            self.assertEqual(cb.answer.await_args.args[0], OWNER_REQUIRED_MESSAGE)

    def test_support_add_has_session_for_aiogram_di(self):
        co = CallableObject(callback=support_add_start)
        self.assertIn("session", co.params)

    async def _add_support(self, *, level: str, db_user, owner: bool) -> tuple[AsyncMock, AsyncMock]:
        cb, state = _cb("adm:st:sup:add"), _state(level=level)
        state.set_state, state.update_data = AsyncMock(), AsyncMock()
        with (
            patch("app.bot.handlers.admin_settings.require_bot_owner", AsyncMock(return_value=owner)),
            patch("app.bot.nav_input.ask_text", new_callable=AsyncMock) as ask,
        ):
            await support_add_start(cb, state, MagicMock(spec=AsyncSession), db_user)
        return cb, ask

    async def test_outside_the_settings_flow_a_handler_runs_only_for_the_owner(self):
        admin = SimpleNamespace(role="admin", telegram_id=42)
        for owner in (False, True):
            with self.subTest(owner=owner):
                _cb_, ask = await self._add_support(level="main", db_user=admin, owner=owner)
                self.assertEqual(ask.await_count, int(owner))

    async def test_inside_the_settings_flow_a_non_admin_is_refused(self):
        cb, ask = await self._add_support(level="admin_settings", db_user=SimpleNamespace(role="user", telegram_id=7),
                                          owner=True)
        ask.assert_not_awaited()
        self.assertEqual(cb.answer.await_args.args[0], feedback.NOT_ADMIN)

    async def test_in_flow_add_support_handler_runs(self):
        cb = _cb("adm:st:sup:add")
        session = MagicMock(spec=AsyncSession)
        db_user = SimpleNamespace(role="admin", telegram_id=42)
        state = _state(level="admin_settings")
        state.set_state = AsyncMock()
        state.update_data = AsyncMock()
        with (
            patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=False)) as gate,
            patch("app.bot.nav_input.ask_text", new_callable=AsyncMock) as ask,
        ):
            await support_add_start(cb, state, session, db_user)
        gate.assert_not_awaited()
        cb.answer.assert_awaited()
        ask.assert_awaited_once()
        self.assertEqual(ask.await_args.kwargs.get("cancel_code"), "adm_set")
        self.assertTrue(ask.await_args.kwargs.get("edit"))

    async def test_in_flow_add_support_skips_owner_middleware(self):
        ran = {}

        async def nxt(event, data):
            ran["ok"] = True
            return "add"

        mw = _RequireBotOwnerPrincipal()
        cb = _cb("adm:st:sup:add")
        state = _state(level="admin_settings")
        out = await mw(
            nxt,
            cb,
            {"session": None, "db_user": OPERATOR, "state": state, "is_reseller_bot": False},
        )
        self.assertEqual(out, "add")
        self.assertTrue(ran.get("ok"))
        cb.answer.assert_not_awaited()

    async def test_in_flow_back_reaches_hub(self):
        cb = _cb("adm:st:hub")
        session = MagicMock(spec=AsyncSession)
        db_user = SimpleNamespace(role="admin", telegram_id=42)
        with (
            patch(
                "app.bot.handlers.admin_settings.get_all_settings",
                new=AsyncMock(return_value={}),
            ),
            patch(
                "app.bot.handlers.admin_settings.safe_edit_text",
                new_callable=AsyncMock,
            ) as edit,
        ):
            await settings_hub(cb, session, db_user, state=_state())
        cb.answer.assert_awaited()
        edit.assert_awaited()
        cb.message.answer.assert_not_awaited()

    async def test_forged_settings_callback_outside_nav_still_denied(self):
        async def nxt(event, data):
            raise AssertionError("must not run")

        mw = _RequireBotOwnerPrincipal()
        cb = _cb("adm:st:sup:add")
        out = await mw(
            nxt,
            cb,
            {
                "session": None,
                "db_user": None,
                "state": _state(level="main"),
                "is_reseller_bot": False,
            },
        )
        self.assertIsNone(out)
        cb.answer.assert_awaited()
        self.assertEqual(cb.answer.await_args.args[0], OWNER_REQUIRED_MESSAGE)

    async def test_settings_fsm_message_in_flow(self):
        msg = SimpleNamespace(text="title", answer=AsyncMock())
        state = _state(level="admin_settings", fsm="SettingsStates:support_title")
        self.assertTrue(
            await bot_admin_settings_in_flow(
                msg,
                {"state": state, "db_user": OPERATOR},
            )
        )

    async def test_unrelated_admin_callback_still_denied(self):
        async def nxt(event, data):
            raise AssertionError("must not run")

        mw = _RequireBotOwnerPrincipal()
        cb = _cb("adm:backup:create")
        cb.data = "adm:backup:create"
        out = await mw(
            nxt,
            cb,
            {
                "session": None,
                "db_user": None,
                "state": _state(level="admin_settings"),
                "is_reseller_bot": False,
            },
        )
        self.assertIsNone(out)
        cb.answer.assert_awaited()


if __name__ == "__main__":
    unittest.main()
