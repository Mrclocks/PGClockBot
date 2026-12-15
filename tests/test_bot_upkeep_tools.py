"""Order purge, trial reset and the server tools in the owner and shop bots.

Rows are deleted or reset only in the signed-in shop, switches set an explicit value, a trial
reset never reaches more customers than the confirmation showed, and the server tools are
for the platform owner only.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.feature_actor import FeatureActor
from app.bot.handlers import order_purge_bot as purge
from app.bot.handlers import server_tools_bot as server
from app.bot.handlers import trial_reset_bot as retrial
from app.db.models import Base, BotUser, Order
from app.services import bot_feedback_texts as feedback
from app.services.order_purge import ORDER_TAGS, rules_from_settings
from app.services.system_health import OK, HealthGroup, HealthItem
from app.services.trial_reset import RetrialGroupCount
from app.services.users import clear_settings_cache, get_all_settings
from tests.dispatcher_support import create_isolated_dispatcher
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 2, 3
OWNER = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "org_status": "active"}
OLD = datetime.now(timezone.utc) - timedelta(days=90)


def _shop_actor(shop_id: int, *permissions: str) -> FeatureActor:
    staff = {"role": "reseller", "bot_user_id": shop_id, "permissions": list(permissions)}
    return FeatureActor(staff=staff, shop_id=shop_id, shop_action="res_order_purge")


def _callback(data: str) -> MagicMock:
    return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class OrderPurgeBotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9602, referral_code="opa", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9603, referral_code="opb", role="reseller"),
                BotUser(id=500, telegram_id=9650, referral_code="opc"),
            ])
            await session.flush()
            session.add_all([
                Order(user_id=500, amount=1000, status="cancelled", reseller_id=SHOP_A, created_at=OLD),
                Order(user_id=500, amount=1000, status="cancelled", reseller_id=SHOP_B, created_at=OLD),
            ])
            await session.commit()
        clear_settings_cache()
        self.cancelled = next(i for i, tag in enumerate(purge.ALL_TAGS) if tag in ORDER_TAGS and tag.status == "cancelled")

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()

    async def rules(self, session, shop_id: int):
        clear_settings_cache()
        return rules_from_settings(await get_all_settings(session, reseller_id=shop_id))

    async def test_switching_a_state_twice_keeps_it_on_for_this_shop_only(self) -> None:
        async with self.sessions() as session:
            for _ in range(2):
                (_text, markup), _alert = await purge._screen(session, _shop_actor(SHOP_A), ["opg", "t", str(self.cancelled), "1"])
            rules_a, rules_b = await self.rules(session, SHOP_A), await self.rules(session, SHOP_B)
        token = purge.ALL_TAGS[self.cancelled].token
        self.assertEqual(rules_a.tags, frozenset({token}))
        self.assertEqual(rules_b.tags, frozenset())
        self.assertIn(f"opg:t:{self.cancelled}:0", _callbacks(markup))

    async def test_a_run_deletes_only_the_signed_in_shops_rows(self) -> None:
        actor = _shop_actor(SHOP_A)
        async with self.sessions() as session:
            await purge._screen(session, actor, ["opg", "t", str(self.cancelled), "1"])
            await purge.DAYS_WIZARD.submit(session, actor, {"days": 1})
            (confirm, _markup), _ = await purge._screen(session, actor, ["opg", "r"])
            self.assertIn("۱", confirm)
            _screen, alert = await purge._screen(session, actor, ["opg", "R"])
            _again, second = await purge._screen(session, actor, ["opg", "R"])
            left = list((await session.scalars(select(Order.reseller_id))).all())
        self.assertIn("۱ سفارش", alert)
        self.assertIn("۰ سفارش", second)
        self.assertEqual(left, [SHOP_B])

    async def test_bad_callbacks_are_refused(self) -> None:
        async with self.sessions() as session:
            for parts in (["opg", "t", "99", "1"], ["opg", "t", "0", "x"], ["opg", "a", "2"], ["opg", "zz"]):
                with self.subTest(parts=parts), self.assertRaises(ValueError):
                    await purge._screen(session, _shop_actor(SHOP_A), parts)

    def test_days_outside_the_range_are_refused(self) -> None:
        parse = purge.DAYS_WIZARD.steps[0].parse
        for raw in ("0", "3651", "-1", "1.5"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse(raw)

    async def test_staff_without_purge_permission_is_refused(self) -> None:
        callback = _callback("opg:h")
        staff = {"role": "reseller", "bot_user_id": SHOP_A, "permissions": ["orders"]}
        with patch("app.bot.feature_actor.resolve_feature_staff", AsyncMock(return_value=staff)):
            await purge.order_purge_callback(callback, MagicMock(), SimpleNamespace(id=SHOP_A), AsyncMock())
        callback.answer.assert_awaited_once_with(feedback.NO_ACCESS, show_alert=True)


class TrialResetBotTests(unittest.IsolatedAsyncioTestCase):
    GROUPS = (
        RetrialGroupCount(key="all", label="همه", trials=9, ready=4),
        RetrialGroupCount(key="buyers", label="<b>خریدار</b>", trials=3, ready=0),
    )

    def test_both_permissions_are_needed(self) -> None:
        for rights in (["trial_users"], ["trial_reset"]):
            with self.subTest(rights=rights), self.assertRaises(PermissionError):
                retrial.reset_scope({"role": "reseller", "bot_user_id": SHOP_A, "permissions": rights})
        both = {"role": "reseller", "bot_user_id": SHOP_A, "permissions": ["trial_users", "trial_reset"]}
        self.assertEqual(retrial.reset_scope(both), SHOP_A)

    async def test_a_reset_uses_the_signed_in_shop_and_the_confirmed_count(self) -> None:
        with (
            patch.object(retrial, "retrial_group_counts", AsyncMock(return_value=self.GROUPS)),
            patch.object(retrial, "reset_trial_group", AsyncMock(return_value=4)) as reset,
        ):
            (_text, _markup), alert = await retrial._screen(MagicMock(), _shop_actor(SHOP_B), ["trr", "A", "all", "4"])
        kwargs = reset.await_args.kwargs
        self.assertEqual((kwargs["shop_id"], kwargs["group"], kwargs["confirmed"]), (SHOP_B, "all", 4))
        self.assertIn("۴", alert)

    async def test_the_confirmation_never_promises_more_than_the_button(self) -> None:
        with patch.object(retrial, "retrial_group_counts", AsyncMock(return_value=self.GROUPS)):
            (text, markup), _ = await retrial._screen(MagicMock(), _shop_actor(SHOP_A), ["trr", "a", "all", "2"])
        self.assertIn("trr:A:all:2", _callbacks(markup))
        self.assertIn("۲", text)

    async def test_bad_group_or_count_is_refused(self) -> None:
        for parts in (["trr", "A", "nobody", "1"], ["trr", "A", "all", "0"], ["trr", "A", "all", "x"]):
            with self.subTest(parts=parts), self.assertRaises(ValueError):
                await retrial._screen(MagicMock(), _shop_actor(SHOP_A), parts)

    def test_home_escapes_labels_and_hides_empty_groups(self) -> None:
        text, markup = retrial.home_view(self.GROUPS)
        self.assertNotIn("<b>خریدار</b>", text)
        self.assertEqual([c for c in _callbacks(markup) if c.startswith("trr:a:")], ["trr:a:all:4"])


class ServerToolsBotTests(unittest.IsolatedAsyncioTestCase):
    HEALTH = (HealthGroup("سرور", (HealthItem("db", "<b>DB</b>", "db", OK, "ok"),)),)

    async def tap(self, data: str, staff: dict | None) -> MagicMock:
        callback = _callback(data)
        with (
            patch.object(server, "resolve_feature_staff", AsyncMock(return_value=staff)),
            patch.object(server, "collect_health", AsyncMock(return_value=self.HEALTH)),
            patch.object(server, "record_maintenance", AsyncMock()) as self.recorded,
            patch.object(server, "safe_edit_text", AsyncMock()) as self.edited,
        ):
            await server.server_tools_callback(callback, MagicMock(), SimpleNamespace(id=1))
        return callback

    async def test_a_shop_owner_is_refused(self) -> None:
        shop = {"role": "reseller", "bot_user_id": SHOP_A}
        for staff in (None, shop):
            callback = await self.tap("srv:h", staff)
            callback.answer.assert_awaited_once_with(feedback.NO_ACCESS, show_alert=True)

    async def test_a_tool_asks_first_then_runs_and_is_recorded(self) -> None:
        with patch.object(server, "clear_caches", return_value=3) as cleared:
            await self.tap("srv:c", OWNER)
            cleared.assert_not_called()
            callback = await self.tap("srv:C", OWNER)
        cleared.assert_called_once()
        self.recorded.assert_awaited_once()
        self.assertIn("۳", callback.answer.await_args.args[0])

    async def test_a_tool_that_cannot_start_says_why_and_records_nothing(self) -> None:
        with patch.object(server, "start_resync", side_effect=ValueError("همگام‌سازی با پنل همین حالا در جریان است")):
            callback = await self.tap("srv:S", OWNER)
        self.recorded.assert_not_awaited()
        self.assertIn("در جریان", callback.answer.await_args.args[0])

    def test_health_lines_are_escaped(self) -> None:
        text, markup = server.home_view(self.HEALTH)
        self.assertNotIn("<b>DB</b>", text)
        self.assertIn("srv:r", _callbacks(markup))

    def test_owner_screen_is_behind_the_owner_gate(self) -> None:
        create_isolated_dispatcher(self)
        names = {type(m).__name__ for m in server.router.callback_query.middleware}
        self.assertIn("_RequireBotOwnerPrincipal", names)


if __name__ == "__main__":
    unittest.main()
