"""Changes the assistant prepares: nothing happens before the owner's own tap, and then exactly once."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select, update

from app.db.models import AssistantAction, BotUser, Plan, ResellerProfile, ShopStaffAction, WalletTransaction
from app.services import assistant_actions as actions
from app.services import assistant_changes as changes
from app.services import assistant_chat as chat
from app.services import assistant_settings
from app.services.assistant_actions import ActionStatus, Asker, decide
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_chat import AssistantProblem, Problem, ask, decide_change
from app.services.assistant_setting_catalog import SETTINGS, SettingKind
from app.services.assistant_tools import CHANGE_READY, CHANGES_READY
from app.services.users import DEFAULT_SETTINGS, SECRET_KEYS, get_setting, set_setting
from app.services.wallet import get_wallet_balance
from tests.assistant_support import OWNER_STAFF, SHOP, AssistantCase, FakeProvider, say, use

SWITCH = "tickets_enabled"
WALLET = {"customer_id": 1, "direction": "credit", "amount": 50000}


class ChangeCase(AssistantCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.connect()
        patcher = patch.object(changes, "schedule_wallet_notice")
        self.wallet_notice = patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("notify_customers", "notify_account_edit"):
            patcher = patch.object(changes, name, AsyncMock())
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    async def prepare(self, tool: str, arguments: dict, asker: Asker | None = None, **options: object) -> chat.Answer:
        with FakeProvider(use(tool, arguments), say("نشد")).patch():
            return await ask(self.Session, asker or self.asker, "این کار را بکن", **options)

    async def prepared(self, tool: str, arguments: dict) -> Card:
        answer = await self.prepare(tool, arguments)
        self.assertEqual([card.kind for card in answer.cards], [CardKind.ACTION], answer.text)
        return answer.cards[0]

    async def approve(self, card: Card) -> Card:
        return await decide_change(self.Session, self.asker, card.entity_id, approve=True)

    async def value(self, statement: object) -> object:
        async with self.Session() as session:
            return await session.scalar(statement)

    async def balance(self, user_id: int = 1) -> int:
        async with self.Session() as session:
            return int(await get_wallet_balance(session, user_id, shop_id=None))


class PreparedChangeTests(ChangeCase):
    async def test_a_change_waits_for_the_tap_and_then_happens_once(self) -> None:
        answer = await self.prepare("change_wallet", WALLET)
        card = answer.cards[0]
        self.assertEqual((answer.text, card.target), (CHANGE_READY, "pending"))
        self.assertIn("۵۰٬۰۰۰", card.subtitle)
        self.assertEqual(await self.balance(), 0)
        results = await asyncio.gather(*(self.approve(card) for _ in range(3)), return_exceptions=True)
        self.assertEqual([r.target for r in results if isinstance(r, Card)], ["done"])
        self.assertEqual({str(r) for r in results if not isinstance(r, Card)}, {actions.ALREADY_DECIDED})
        self.assertEqual(await self.balance(), 50000)
        self.assertEqual(await self.value(select(func.count()).select_from(WalletTransaction)), 1)
        self.assertEqual(await self.value(select(ShopStaffAction.action)), "wallet_credit")
        self.wallet_notice.assert_called_once()

    async def test_only_the_person_it_was_shown_to_can_decide(self) -> None:
        card = await self.prepared("change_wallet", WALLET)
        for stranger in (
            Asker("bot:999", self.asker.scope), Asker("web:1", self.asker.scope), Asker("bot:100001", self.shop_asker.scope),
        ):
            with self.assertRaisesRegex(ValueError, actions.NOT_FOUND):
                await decide(self.Session, stranger, card.entity_id, approve=True)
        self.assertEqual(await self.balance(), 0)

    async def test_an_old_or_cancelled_proposal_is_dead(self) -> None:
        card = await self.prepared("change_wallet", WALLET)
        dropped = await decide_change(self.Session, self.asker, card.entity_id, approve=False)
        self.assertEqual(dropped.target, "cancelled")
        with self.assertRaisesRegex(ValueError, actions.ALREADY_DECIDED):
            await self.approve(card)
        late = await self.prepared("change_wallet", WALLET)
        self.assertNotEqual(late.entity_id, card.entity_id)
        async with self.Session() as session:
            old = datetime.now(timezone.utc) - actions.CONFIRM_WITHIN - timedelta(minutes=1)
            await session.execute(update(AssistantAction).values(created_at=old))
            await session.commit()
        with self.assertRaisesRegex(ValueError, actions.EXPIRED):
            await self.approve(late)
        self.assertEqual(await self.balance(), 0)

    async def test_switching_off_stops_waiting_changes(self) -> None:
        card = await self.prepared("change_wallet", WALLET)
        await self.switch(False)
        with self.assertRaises(AssistantProblem) as caught:
            await self.approve(card)
        self.assertEqual((caught.exception.kind, await self.balance()), (Problem.OFF, 0))

    async def test_an_unknown_outcome_is_said_and_never_repeated(self) -> None:
        card = await self.prepared("change_service_quota", {"service_id": 11, "direction": "add", "gb": 5})
        silent = AsyncMock(side_effect=RuntimeError("panel detail"))
        with patch.object(changes, "admin_extend_service", silent), self.assertLogs(actions.logger, "ERROR"):
            after = await self.approve(card)
        self.assertEqual((after.target, after.subtitle), ("unknown", actions.UNKNOWN))
        with self.assertRaisesRegex(ValueError, actions.ALREADY_DECIDED):
            await self.approve(card)
        self.assertEqual(silent.await_count, 1)
        self.notify_customers.assert_not_awaited()

    async def test_a_process_that_died_in_the_middle_reads_as_unknown(self) -> None:
        card = await self.prepared("change_wallet", WALLET)
        async with self.Session() as session:
            started = datetime.now(timezone.utc) - actions.RUNNING_AT_MOST - timedelta(minutes=1)
            await session.execute(update(AssistantAction).values(status=ActionStatus.RUNNING.value, decided_at=started))
            await session.commit()
            shown = await actions.change_card(session, self.asker, card.entity_id)
        self.assertEqual((shown.target, shown.subtitle), ("unknown", actions.UNKNOWN))

    async def test_asking_twice_shows_the_same_proposal(self) -> None:
        first, second = [await self.prepared("change_wallet", WALLET) for _ in range(2)]
        self.assertEqual(first.entity_id, second.entity_id)

    async def test_a_typed_yes_confirms_only_the_one_change_just_shown(self) -> None:
        answer = await self.prepare("change_wallet", WALLET)
        silent = FakeProvider()
        with silent.patch():
            done = await ask(self.Session, self.asker, "تأیید کن!", chat_key=answer.chat_key)
        self.assertEqual((done.cards[0].target, silent.requests, await self.balance()), ("done", [], 50000))
        # Nothing waits any more, so the same word is an ordinary message.
        provider = FakeProvider(say("چیزی منتظر نیست."))
        with provider.patch():
            await ask(self.Session, self.asker, "تایید", chat_key=answer.chat_key)
        self.assertEqual((len(provider.requests), await self.balance()), (1, 50000))

    async def test_two_waiting_changes_need_their_own_buttons(self) -> None:
        both = use("change_wallet", WALLET)
        both["content"].append({"type": "tool_use", "id": "call_2", "name": "change_plan",
                                "input": {"plan_id": 50, "field": "price", "value": "200000"}})
        with FakeProvider(both).patch():
            answer = await ask(self.Session, self.asker, "هر دو کار")
        self.assertEqual((answer.text, len(answer.cards)), (CHANGES_READY, 2))
        with FakeProvider(say("کدام؟")).patch():
            await ask(self.Session, self.asker, "بله", chat_key=answer.chat_key)
        self.assertEqual(await self.balance(), 0)

    async def test_the_chat_shows_the_present_state_and_erasing_removes_it(self) -> None:
        answer = await self.prepare("change_wallet", WALLET)
        await self.approve(answer.cards[0])
        provider = FakeProvider(say("انجام شده."))
        with provider.patch():
            await ask(self.Session, self.asker, "چی شد؟ انجام دادی؟", chat_key=answer.chat_key)
        self.assertIn("انجام شد", provider.bodies[0]["messages"][1]["content"])
        async with self.Session() as session:
            await assistant_settings.erase_everything(session, shop_id=None)
        self.assertEqual(await self.value(select(func.count()).select_from(AssistantAction)), 0)


class ChangeRuleTests(ChangeCase):
    async def test_a_setting_changes_with_a_record(self) -> None:
        async with self.Session() as session:
            await set_setting(session, SWITCH, "1")
        card = await self.prepared("change_setting", {"setting": SWITCH, "value": "off"})
        self.assertIn("خاموش", card.subtitle)
        self.assertEqual((await self.approve(card)).target, "done")
        async with self.Session() as session:
            self.assertEqual(await get_setting(session, SWITCH), "0")
        row = (await self._audit())[0]
        self.assertEqual((row.action, row.reason), ("setting_off", SWITCH))

    async def _audit(self) -> list[ShopStaffAction]:
        async with self.Session() as session:
            return list(await session.scalars(select(ShopStaffAction)))

    async def test_a_value_changed_meanwhile_is_not_overwritten(self) -> None:
        setting = await self.prepared("change_setting", {"setting": SWITCH, "value": "off"})
        plan = await self.prepared("change_plan", {"plan_id": 50, "field": "price", "value": "200000"})
        async with self.Session() as session:
            await set_setting(session, SWITCH, "0")
            await session.execute(update(Plan).where(Plan.id == 50).values(price=170000))
            await session.commit()
        for card in (setting, plan):
            after = await self.approve(card)
            self.assertEqual((after.target, after.subtitle), ("failed", changes.STALE))
        self.assertEqual(await self.value(select(Plan.price).where(Plan.id == 50)), 170000)
        self.assertEqual(await self._audit(), [])

    async def test_a_gateway_that_is_not_set_up_is_not_switched_on(self) -> None:
        async def refuse(_session: object, _values: object, *, reseller_id: int | None) -> str:
            return "کلید درگاه وارد نشده است."

        with patch.dict(changes.GATEWAY_ENABLE_CHECKS, {SWITCH: refuse}):
            async with self.Session() as session:
                await set_setting(session, SWITCH, "0")
            card = await self.prepared("change_setting", {"setting": SWITCH, "value": "on"})
            after = await self.approve(card)
        self.assertEqual((after.target, after.subtitle), ("failed", "کلید درگاه وارد نشده است."))

    async def test_each_plan_field(self) -> None:
        for field, value, column, stored in (
            ("price", "200000", Plan.price, 200000), ("days", "0", Plan.duration_days, 0),
            ("gb", "50", Plan.data_limit_gb, 50), ("name", "پلن <b>ویژه</b>", Plan.name, "پلن <b>ویژه</b>"),
            ("active", "off", Plan.is_active, False),
        ):
            with self.subTest(field=field):
                card = await self.prepared("change_plan", {"plan_id": 50, "field": field, "value": value})
                self.assertNotEqual(await self.value(select(column).where(Plan.id == 50)), stored)
                self.assertEqual((await self.approve(card)).target, "done")
                self.assertEqual(await self.value(select(column).where(Plan.id == 50)), stored)

    async def test_refused_changes_store_nothing(self) -> None:
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=SHOP))
            await session.commit()
        secret = next(key for key in SECRET_KEYS if key in SETTINGS)
        refused = [
            ("change_setting", {"setting": secret, "value": "x"}),
            ("change_setting", {"setting": "backup_include_env", "value": "on"}),
            ("change_setting", {"setting": "assistant_enabled", "value": "off"}),
            ("change_setting", {"setting": "no_such_key", "value": "on"}),
            ("change_plan", {"plan_id": 52, "field": "price", "value": "1000"}),
            ("change_plan", {"plan_id": 50, "field": "price", "value": "-5"}),
            ("change_plan", {"plan_id": 50, "field": "owner_reseller_id", "value": "1"}),
            ("change_plan", {"plan_id": 50, "field": "price", "value": "150000"}),
            ("change_service_quota", {"service_id": 13, "direction": "add", "gb": 5}),
            ("change_service_quota", {"service_id": 10, "direction": "add"}),
            ("change_service_state", {"service_id": 10, "state": "on"}),
            ("change_wallet", {"customer_id": 3, "direction": "credit", "amount": 5000}),
            ("change_wallet", {"customer_id": SHOP, "direction": "credit", "amount": 5000}),
            ("change_wallet", {"customer_id": 1, "direction": "debit", "amount": 5000}),
            ("change_wallet", {"customer_id": 1, "direction": "credit", "amount": 10}),
            ("change_wallet", {"customer_id": 1, "direction": "credit", "amount": 5000.5}),
            ("change_customer_block", {"customer_id": 4, "state": "blocked"}),
            ("change_customer_block", {"customer_id": 3, "state": "blocked"}),
        ]
        for tool, arguments in refused:
            with self.subTest(tool=tool, arguments=arguments):
                self.assertEqual((await self.prepare(tool, arguments)).cards, ())
        self.assertEqual(await self.value(select(func.count()).select_from(AssistantAction)), 0)

    async def test_a_shop_or_a_conversation_without_staff_prepares_nothing(self) -> None:
        await self.connect(shop_id=SHOP)
        reader = Asker("bot:100001", changes.ToolScope(None, lambda _query: []))
        shop = Asker("bot:100002", changes.ToolScope(SHOP, lambda _query: [], dict(OWNER_STAFF)))
        for asker in (reader, shop):
            for tool, arguments in (
                ("change_wallet", {**WALLET, "customer_id": 3}), ("change_plan", {"plan_id": 52, "field": "price", "value": "5000"}),
                ("change_setting", {"setting": SWITCH, "value": "off"}),
            ):
                self.assertEqual((await self.prepare(tool, arguments, asker)).cards, ())

    async def test_blocking_and_unblocking(self) -> None:
        for state, blocked in (("blocked", True), ("unblocked", False)):
            card = await self.prepared("change_customer_block", {"customer_id": 1, "state": state, "reason": "تخلف"})
            self.assertIn("تخلف", card.subtitle)
            self.assertEqual((await self.approve(card)).target, "done")
            self.assertEqual(await self.value(select(BotUser.is_blocked).where(BotUser.id == 1)), blocked)
        self.assertEqual([row.action for row in await self._audit()], ["customer_block", "customer_unblock"])
        self.assertEqual(self.notify_account_edit.await_count, 2)

    async def test_a_service_gets_its_days_and_volume_with_notice(self) -> None:
        extend = AsyncMock()
        with patch.object(changes, "admin_extend_service", extend):
            card = await self.prepared("change_service_quota", {"service_id": 11, "direction": "reduce", "gb": 5, "days": 3})
            self.assertIn("کمتر", card.subtitle)
            self.assertEqual((await self.approve(card)).target, "done")
        self.assertEqual((extend.await_args.kwargs["extra_days"], extend.await_args.kwargs["extra_gb"]), (-3, -5))
        self.notify_customers.assert_awaited_once()

    async def test_two_changes_of_one_service_run_one_after_the_other(self) -> None:
        running, most = 0, 0

        async def slow(*_args: object, **_options: object) -> None:
            nonlocal running, most
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.05)
            running -= 1

        with patch.object(changes, "admin_extend_service", slow):
            cards = [await self.prepared("change_service_quota", {"service_id": 11, "direction": "add", "gb": n}) for n in (5, 6)]
            done = await asyncio.gather(*(self.approve(card) for card in cards))
        self.assertEqual(([card.target for card in done], most), (["done", "done"], 1))

    async def test_a_service_goes_off_and_on_through_the_hold(self) -> None:
        hold = AsyncMock()
        with patch.object(changes, "hold_service", hold):
            card = await self.prepared("change_service_state", {"service_id": 10, "state": "off"})
            self.assertEqual((await self.approve(card)).target, "done")
        self.assertEqual(hold.await_args.args[2:], (10, changes.DEFAULT_REASON))


class SettingCatalogTests(ChangeCase):
    async def test_a_setting_nobody_saved_shows_the_default_the_bot_uses(self) -> None:
        provider = FakeProvider(use("find_settings", {"query": "کارت به کارت", "finish": True}))
        with provider.patch():
            answer = await ask(self.Session, self.asker, "کارت به کارت روشنه؟")
        default = "روشن" if DEFAULT_SETTINGS["pay_card_enabled"] == "1" else "خاموش"
        self.assertEqual((answer.cards[0].title, answer.cards[0].badge), ("کارت به کارت", default))

    async def test_values_are_read_but_never_a_secret(self) -> None:
        async with self.Session() as session:
            for key in SECRET_KEYS:
                if key in SETTINGS:
                    await set_setting(session, key, "SECRET-VALUE-123")
        labels = {info.label for key, info in SETTINGS.items() if key in SECRET_KEYS}
        for label in labels:
            provider = FakeProvider(use("find_settings", {"query": label}), say("x"))
            with provider.patch():
                await ask(self.Session, self.asker, "تنظیم را ببین")
            self.assertNotIn("SECRET-VALUE", json.dumps(provider.bodies))
        self.assertTrue(labels)
        self.assertTrue(all(SETTINGS[key].kind is SettingKind.OTHER for key in SECRET_KEYS if key in SETTINGS))
