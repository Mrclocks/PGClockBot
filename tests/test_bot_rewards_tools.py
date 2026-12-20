"""Invite gifts, random discounts and automatic discount rules in the owner and shop bots.

Covers the step-by-step form (re-authorized on every step, one save per request key), each
screen's shop isolation (the shop comes from the signed-in staff, never from callback data),
repeated taps that must change nothing the second time, escaping and callback size.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import feature_actor as feature_actor_module
from app.bot import form_wizard as wz
from app.bot.feature_actor import FeatureActor
from app.bot.handlers import discount_rule_bot, random_discount_bot, referral_gift_bot
from app.bot.shop_marketing_entries import (
    SHOP_DISCOUNT_RULES_ACTION,
    SHOP_RANDOM_DISCOUNTS_ACTION,
    SHOP_REFERRAL_GIFTS_ACTION,
)
from app.db.models import Base, BotUser, DiscountRule, RandomDiscount
from app.services import bot_feedback_texts as feedback
from app.services.referral_gift_settings import KIND_DURATION, KIND_VOLUME, load_settings
from app.services.reward_grant_review import OUTCOME_APPLIED, OUTCOME_RETURNED
from app.services.users import clear_settings_cache
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 2, 3
OWNER_STAFF = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "org_status": "active"}
HOSTILE = "<b>x</b>"


def _shop_staff(shop_id: int, *permissions: str) -> dict:
    return {"role": "reseller", "bot_user_id": shop_id, "permissions": list(permissions)}


def _shop_actor(shop_id: int, permission: str, action: str) -> FeatureActor:
    return FeatureActor(staff=_shop_staff(shop_id, permission), shop_id=shop_id, shop_action=action)


def _callback(data: str) -> MagicMock:
    return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())


def _assert_callbacks_fit(test: unittest.TestCase, markup: InlineKeyboardMarkup) -> None:
    for row in markup.inline_keyboard:
        for button in row:
            test.assertLessEqual(len(button.callback_data.encode()), 64, button.callback_data)


class WholeNumberTests(unittest.TestCase):
    def test_only_whole_numbers_in_range_pass(self) -> None:
        parse = wz.whole_number("عدد", 1, 100)
        self.assertEqual(parse("۵۰"), 50)
        for raw in ("0", "101", "-1", "1.5", "nan", "1e2", "", "abc"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse(raw)

    def test_wizard_keys_fit_callback_data(self) -> None:
        for key in wz.WIZARDS:
            self.assertLessEqual(len(f"wz:{key}:c:99".encode()), 64)
        with self.assertRaises(ValueError):
            wz.register_wizard(wz.Wizard(
                key="has:colon", title="t", steps=(), authorize=AsyncMock(), submit=AsyncMock(), back=lambda _a: "x",
            ))


class FormWizardFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.allowed = True
        self.saved: list[dict] = []

        async def authorize(_session, _ctx):
            return "actor" if self.allowed else None

        async def submit(_session, _actor, values):
            self.saved.append(values)
            return "done"

        self.wizard = wz.register_wizard(wz.Wizard(
            key="tst",
            title="Test",
            steps=(
                wz.Step("title", "Title", "Send a title", parse=str.strip),
                wz.Step("kind", "Kind", "Pick", choices=(wz.Choice("p", "Percent"), wz.Choice("a", "Fixed sum"))),
                wz.Step("amount", "Amount", "How much", parse=wz.whole_number("Amount", 1, 1000),
                        when=lambda v: v.get("kind") == "a"),
            ),
            authorize=authorize,
            submit=submit,
            back=lambda _actor: "tst:home",
        ))
        self.state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))
        self.user = SimpleNamespace(id=1)
        patches = [
            patch.object(wz, "ask_text", AsyncMock()),
            patch.object(wz, "safe_edit_text", AsyncMock()),
        ]
        self.ask, self.edit = (p.start() for p in patches)
        for p in patches:
            self.addCleanup(p.stop)
        self.addCleanup(wz.WIZARDS.pop, "tst", None)

    async def tap(self, data: str) -> MagicMock:
        callback = _callback(data)
        await wz.wizard_callback(callback, MagicMock(), self.user, self.state)
        return callback

    async def send(self, text: str) -> MagicMock:
        message = MagicMock(text=text, answer=AsyncMock())
        await wz.wizard_input(message, MagicMock(), self.user, self.state)
        return message

    async def step(self) -> int:
        return int((await self.state.get_data())[wz.STATE_KEY]["step"])

    async def test_full_form_saves_once_with_a_request_key(self) -> None:
        await self.tap("wz:tst:go")
        self.assertEqual(await self.step(), 0)
        await self.send(HOSTILE)
        self.assertEqual(await self.step(), 1)
        await self.tap("wz:tst:c:1")
        self.assertEqual(await self.step(), 2)
        refused = await self.send("1.5")
        refused.answer.assert_awaited_once()
        self.assertEqual(await self.step(), 2)
        summary = await self.send("500")
        shown = summary.answer.await_args.args[0]
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", shown)
        self.assertNotIn(HOSTILE, shown)
        self.assertIn("Kind: <b>Fixed sum</b>", shown)

        await self.tap("wz:tst:ok")
        again = await self.tap("wz:tst:ok")
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.saved[0]["amount"], 500)
        self.assertEqual(self.saved[0]["kind"], "a")
        self.assertEqual(len(self.saved[0][wz.REQUEST_KEY]), 32)
        again.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)

    async def test_a_skipped_step_is_not_asked(self) -> None:
        await self.tap("wz:tst:go")
        await self.send("t")
        await self.tap("wz:tst:c:0")
        await self.tap("wz:tst:ok")
        self.assertNotIn("amount", self.saved[0])

    async def test_permission_taken_away_mid_form_stops_it(self) -> None:
        await self.tap("wz:tst:go")
        await self.send("t")
        await self.tap("wz:tst:c:0")
        self.allowed = False
        callback = await self.tap("wz:tst:ok")
        callback.answer.assert_awaited_once_with(feedback.NO_ACCESS, show_alert=True)
        self.assertEqual(self.saved, [])

    async def test_a_choice_out_of_range_or_out_of_turn_is_refused(self) -> None:
        await self.tap("wz:tst:go")
        early = await self.tap("wz:tst:c:0")
        early.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)
        await self.send("t")
        wrong = await self.tap("wz:tst:c:7")
        wrong.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)
        unknown = await self.tap("wz:nope:go")
        unknown.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)


class _ShopDatabase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9802, referral_code="rwa", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9803, referral_code="rwb", role="reseller"),
            ])
            await session.commit()
        clear_settings_cache()

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()


class RandomDiscountBotTests(_ShopDatabase):
    def actor(self, shop_id: int) -> FeatureActor:
        return _shop_actor(shop_id, "random_discounts", SHOP_RANDOM_DISCOUNTS_ACTION)

    def values(self, key: str) -> dict:
        return {"title": HOSTILE, "mode": "automatic", "kind": "percent", "minimum": 5, "maximum": 10,
                "window": 30, wz.REQUEST_KEY: key}

    async def count(self) -> int:
        async with self.sessions() as session:
            return int(await session.scalar(select(func.count()).select_from(RandomDiscount)))

    async def test_repeated_save_creates_one_discount_and_escapes_the_title(self) -> None:
        async with self.sessions() as session:
            first = await random_discount_bot._create(session, self.actor(SHOP_A), self.values("c" * 32))
            await random_discount_bot._create(session, self.actor(SHOP_A), self.values("c" * 32))
        self.assertEqual(await self.count(), 1)
        self.assertNotIn(HOSTILE, first)
        async with self.sessions() as session:
            discount = await session.scalar(select(RandomDiscount))
        self.assertEqual(discount.reseller_id, SHOP_A)
        text, markup = random_discount_bot.item_view(discount)
        self.assertNotIn(HOSTILE, text)
        _assert_callbacks_fit(self, markup)

    async def test_another_shop_cannot_stop_the_discount(self) -> None:
        async with self.sessions() as session:
            await random_discount_bot._create(session, self.actor(SHOP_A), self.values("a" * 32))
            discount_id = await session.scalar(select(RandomDiscount.id))
            with self.assertRaises(ValueError):
                await random_discount_bot._screen(session, self.actor(SHOP_B), ["rnd", "X", str(discount_id)])
        async with self.sessions() as session:
            self.assertTrue(await session.scalar(select(RandomDiscount.is_active)))

    async def test_stopping_twice_keeps_it_stopped(self) -> None:
        async with self.sessions() as session:
            await random_discount_bot._create(session, self.actor(SHOP_A), self.values("b" * 32))
            discount_id = await session.scalar(select(RandomDiscount.id))
            for _ in range(2):
                text, markup = await random_discount_bot._screen(session, self.actor(SHOP_A), ["rnd", "X", str(discount_id)])
        self.assertIn("متوقف", text)
        self.assertNotIn(f"rnd:x:{discount_id}", {b.callback_data for row in markup.inline_keyboard for b in row})

    async def test_staff_without_the_permission_is_refused(self) -> None:
        callback = _callback("rnd:h")
        with patch.object(feature_actor_module, "resolve_feature_staff", AsyncMock(return_value=_shop_staff(SHOP_A))):
            async with self.sessions() as session:
                await random_discount_bot.random_discount_callback(callback, session, SimpleNamespace(id=SHOP_A), AsyncMock())
        callback.answer.assert_awaited_once_with(feedback.NO_ACCESS, show_alert=True)


class DiscountRuleBotTests(_ShopDatabase):
    def actor(self, shop_id: int) -> FeatureActor:
        return _shop_actor(shop_id, "discount_rules", SHOP_DISCOUNT_RULES_ACTION)

    async def create(self, shop_id: int) -> int:
        values = {"name": HOSTILE, "audience": "all", "events": "new", "mode": "percent", "percent": 10,
                  "max_per_order": 0, "min_order": 0, "ends_days": 0}
        async with self.sessions() as session:
            done = await discount_rule_bot._create(session, self.actor(shop_id), values)
            self.assertNotIn(HOSTILE, done)
            return int(await session.scalar(select(DiscountRule.id).where(DiscountRule.shop_id == shop_id)))

    async def test_switch_carries_its_target_so_a_repeat_changes_nothing(self) -> None:
        rule_id = await self.create(SHOP_A)
        async with self.sessions() as session:
            for _ in range(2):
                text, markup = await discount_rule_bot._screen(session, self.actor(SHOP_A), ["drl", "e", str(rule_id), "0"])
            rule = await session.get(DiscountRule, rule_id)
        self.assertFalse(rule.enabled)
        self.assertNotIn(HOSTILE, text)
        self.assertIn(f"drl:e:{rule_id}:1", {b.callback_data for row in markup.inline_keyboard for b in row})
        _assert_callbacks_fit(self, markup)

    async def test_another_shop_cannot_switch_or_delete_the_rule(self) -> None:
        rule_id = await self.create(SHOP_A)
        async with self.sessions() as session:
            for parts in (["drl", "e", str(rule_id), "0"], ["drl", "X", str(rule_id)]):
                with self.subTest(parts=parts), self.assertRaises(ValueError):
                    await discount_rule_bot._screen(session, self.actor(SHOP_B), parts)
                await session.rollback()
        async with self.sessions() as session:
            self.assertTrue((await session.get(DiscountRule, rule_id)).enabled)

    async def test_a_percent_above_the_cap_is_refused_by_the_form(self) -> None:
        percent_step = next(step for step in discount_rule_bot.CREATE_WIZARD.steps if step.field == "percent")
        with self.assertRaises(ValueError):
            percent_step.parse("95")


class ReferralGiftBotTests(_ShopDatabase):
    def actor(self, shop_id: int) -> FeatureActor:
        return _shop_actor(shop_id, "referral_gifts", SHOP_REFERRAL_GIFTS_ACTION)

    async def test_switch_on_twice_stays_on_and_leaves_other_shops_alone(self) -> None:
        async with self.sessions() as session:
            for _ in range(2):
                text, markup = await referral_gift_bot._screen(session, self.actor(SHOP_A), ["rfg", "en", "1"])
            clear_settings_cache()
            self.assertTrue((await load_settings(session, SHOP_A)).enabled)
            self.assertFalse((await load_settings(session, SHOP_B)).enabled)
        self.assertIn("rfg:en:0", {b.callback_data for row in markup.inline_keyboard for b in row})
        _assert_callbacks_fit(self, markup)

    async def test_gift_and_number_forms_save_the_shops_settings(self) -> None:
        async with self.sessions() as session:
            actor = self.actor(SHOP_A)
            await referral_gift_bot.INVITER_WIZARD.submit(session, actor, {"kind": KIND_DURATION, f"amount_{KIND_DURATION}": 7})
            await referral_gift_bot.NUMBER_WIZARDS["hold_hours"].submit(session, actor, {"value": "12"})
            clear_settings_cache()
            settings = await load_settings(session, SHOP_A)
            other = await load_settings(session, SHOP_B)
        self.assertEqual((settings.inviter.kind, settings.inviter.amount), (KIND_DURATION, 7))
        self.assertEqual(settings.hold_hours, 12)
        self.assertEqual(other.inviter.amount, 0)
        self.assertEqual(other.inviter.kind, KIND_VOLUME)

    def test_use_period_below_one_day_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            referral_gift_bot.NUMBER_WIZARDS["expire_days"].steps[0].parse("0")

    async def test_decisions_use_the_signed_in_shop_and_the_right_outcome(self) -> None:
        for code, outcome in (("a", OUTCOME_APPLIED), ("b", OUTCOME_RETURNED)):
            with (
                patch.object(referral_gift_bot, "resolve_grant", AsyncMock()) as resolved,
                patch.object(referral_gift_bot, "list_grants", AsyncMock(return_value=[])),
            ):
                result = await referral_gift_bot._screen(MagicMock(), self.actor(SHOP_B), ["rfg", code, "41"])
            self.assertIsInstance(result, str)
            self.assertEqual(resolved.await_args.args[1:], (SHOP_B, 41))
            self.assertEqual(resolved.await_args.kwargs["outcome"], outcome)

    def test_grant_view_escapes_customer_text(self) -> None:
        grant = SimpleNamespace(id=5, source="referral_inviter", kind="volume", amount=3)
        row = SimpleNamespace(grant=grant, customer=HOSTILE, service=HOSTILE)
        with patch.object(referral_gift_bot, "grant_amount_label", return_value="۳ گیگابایت"):
            text, markup = referral_gift_bot.grant_view(row)
        self.assertNotIn(HOSTILE, text)
        _assert_callbacks_fit(self, markup)


class HubWiringTests(unittest.TestCase):
    def test_owner_hub_back_and_shop_group_back_differ(self) -> None:
        owner = FeatureActor(staff=OWNER_STAFF, shop_id=None, shop_action=SHOP_REFERRAL_GIFTS_ACTION)
        shop = _shop_actor(SHOP_A, "referral_gifts", SHOP_REFERRAL_GIFTS_ACTION)
        self.assertNotEqual(owner.hub_back, shop.hub_back)

    def test_list_screens_fit_callback_limits(self) -> None:
        for _text, markup in (
            random_discount_bot.list_view([], "nv:adm:marketing"),
            discount_rule_bot.list_view([], "nv:adm:marketing", now=datetime.now(timezone.utc)),
            referral_gift_bot.review_view([], "rfg:h"),
        ):
            _assert_callbacks_fit(self, markup)


if __name__ == "__main__":
    unittest.main()
