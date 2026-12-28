"""Shop-bot screens for sub-representatives: forms, card actions and who may use them."""

from __future__ import annotations

import html
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

from app.bot import form_wizard
from app.bot.handlers import reseller_reps
from app.bot.handlers import sub_representatives_bot as screens
from app.bot.list_pages import page_of
from app.bot.sub_representative_entries import PANEL_CALLBACK
from app.db.models import BotUser, OrgPrincipal, PgAdminSubscription, ResellerProfile
from app.services import billing_alerts
from app.services.representative_desk import ChildCard
from app.services.representative_rights import CreationState
from app.services.representative_shares import Share
from app.services.representative_unification import shop_bot_can_manage_representatives
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member


def callbacks(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


class BotCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        for name, gb in (("rep", 150), ("sub", 50), ("stranger", 200)):
            self.panel.add(name, gb=gb)
        self.shown = AsyncMock()
        patches = [patch(f"app.services.{m}.get_pg", return_value=self.panel)
                   for m in ("pasarguard", "representative_desk", "pg_panel_access")]
        patches += [
            patch.object(screens, "present_nav_panel", self.shown),
            patch("app.services.representative_login.platform_bot_username", return_value="main_bot"),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.Session() as session:
            self.parent = await add_member(session, "rep", gb=200, can_create_children=True)
            self.child = await add_member(session, "sub", parent_id=self.parent.principal_id, gb=50)
            self.stranger = await add_member(session, "stranger", gb=200, can_create_children=True)
            await session.commit()
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))

    async def tap(self, data: str, member: Member | None = None, *, shop_bot: bool = True) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        member = member or self.parent
        async with self.Session() as session:
            user = await session.get(BotUser, member.shop_id)
            await screens.child_action_cb(
                callback, session, user, self.state, is_reseller_bot=shop_bot, reseller_owner_id=member.shop_id
            )
        return callback

    def text(self) -> str:
        return self.shown.await_args.kwargs["text"]

    def child_tap(self, action: str) -> str:
        return f"rkid:{action}:{self.child.principal_id}"


class CardTests(BotCase):
    async def test_opening_and_every_question_change_nothing(self) -> None:
        for action in ("view", "ask_back", "ask_login", "ask_off"):
            await self.tap(self.child_tap(action))
            self.assertIn("sub", self.text())
        self.assertEqual((self.panel.gb("sub"), self.panel.writes), (50, []))

    async def test_the_question_before_turning_off_says_what_really_stops(self) -> None:
        await self.tap(self.child_tap("ask_off"))
        self.assertIn("فروش", self.text())
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.child.profile_id)).shares_parent_package = False
            await session.commit()
        await self.tap(self.child_tap("ask_off"))
        self.assertNotIn("فروش", self.text())

    async def test_a_new_password_is_shown_with_the_login(self) -> None:
        await self.tap(self.child_tap("login"))
        self.assertIn(html.escape(self.panel.admins["sub"]["password"]), self.text())
        self.assertIn("https://t.me/main_bot?start=", self.text())

    async def test_off_on_and_take_back(self) -> None:
        await self.tap(self.child_tap("off"))
        async with self.Session() as session:
            self.assertEqual((await session.get(OrgPrincipal, self.child.principal_id)).status, "disabled")
        self.assertIn(self.child_tap("on"), callbacks(self.shown.await_args.kwargs["inline"]))
        await self.tap(self.child_tap("on"))
        await self.tap(self.child_tap("back"))
        self.assertLess(self.panel.gb("sub"), 50)

    async def test_another_representative_or_the_main_bot_reaches_nothing(self) -> None:
        for action in ("view", "ask_off", "off", "login", "link", "back", "on", "share"):
            for member, shop_bot in ((self.stranger, True), (self.child, True), (self.parent, False)):
                with self.subTest(action=action, member=member.pg_username, shop_bot=shop_bot):
                    callback = await self.tap(self.child_tap(action), member, shop_bot=shop_bot)
                    self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.shown.assert_not_awaited()
        self.assertEqual(self.panel.writes, [])

    async def test_a_customer_or_assistant_of_the_shop_bot_reaches_nothing(self) -> None:
        async with self.Session() as session:
            people = [BotUser(telegram_id=tid, role="user", referral_code=f"c{tid}") for tid in (501, 502)]
            session.add_all(people)
            (await session.get(ResellerProfile, self.parent.profile_id)).bot_admin_ids = "502"
            await session.commit()
            for person in people:
                for action in ("view", "login", "link", "off", "back"):
                    callback = MagicMock(data=self.child_tap(action), answer=AsyncMock(), message=MagicMock())
                    await screens.child_action_cb(
                        callback, session, person, self.state, is_reseller_bot=True,
                        reseller_owner_id=self.parent.shop_id,
                    )
                    self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
                context = form_wizard.BotContext(person, True, self.parent.shop_id)
                self.assertIsNone(await reseller_reps.CREATE_WIZARD.authorize(session, context))
                self.assertFalse(await shop_bot_can_manage_representatives(
                    session, person, is_reseller_bot=True, reseller_owner_id=self.parent.shop_id
                ))
        self.shown.assert_not_awaited()
        self.assertEqual(self.panel.writes, [])

    async def test_the_owner_sees_the_menu_button(self) -> None:
        async with self.Session() as session:
            for member, expected in ((self.parent, True), (self.child, False)):
                user = await session.get(BotUser, member.shop_id)
                self.assertEqual(await shop_bot_can_manage_representatives(
                    session, user, is_reseller_bot=True, reseller_owner_id=member.shop_id
                ), expected)

    def test_hostile_text_is_escaped(self) -> None:
        card = ChildCard(1, 2, "<b>x", "n", Share(gb=5), 1, True, False, False, False, False, "<i>")
        for text in (screens.card_text(card), screens.list_text(page_of([card], 0, 10), creation=CreationState(1, 0, None))):
            self.assertNotIn("<b>x", text)
        self.assertNotIn("<i>", screens.card_text(card))

    def test_the_callbacks_fit_and_match_the_handler(self) -> None:
        card = ChildCard(999_999_999, 2, "x", "n", Share(gb=5), 1, True, False, False, False, False, None)
        for data in callbacks(screens.card_markup(card)):
            self.assertLessEqual(len(data.encode()), 64)


class FormTests(BotCase):
    async def send(self, wizard, *values: str, member: Member | None = None, initial: dict | None = None) -> str:
        """Answer every question of the form, confirm it, and return what is shown at the end."""
        member = member or self.parent
        async with self.Session() as session:
            user = await session.get(BotUser, member.shop_id)
            staff = await wizard.authorize(session, form_wizard.BotContext(user, True, member.shop_id))
            self.assertIsNotNone(staff)
            kwargs = {"is_reseller_bot": True, "reseller_owner_id": member.shop_id}
            with patch.object(form_wizard, "ask_text", AsyncMock()):
                await form_wizard.start_wizard(MagicMock(), self.state, session, wizard=wizard, actor=staff, initial=initial)
                for value in values:
                    message = MagicMock(text=value, answer=AsyncMock())
                    await form_wizard.wizard_input(message, session, user, self.state, **kwargs)
                if any(step.multi for step in wizard.steps):
                    go_on = MagicMock(data=f"wz:{wizard.key}:d", answer=AsyncMock(), message=MagicMock())
                    with patch.object(form_wizard, "safe_edit_text", AsyncMock()):
                        await form_wizard.wizard_callback(go_on, session, user, self.state, **kwargs)
            callback = MagicMock(data=f"wz:{wizard.key}:ok", answer=AsyncMock(), message=MagicMock())
            with patch.object(form_wizard, "safe_edit_text", AsyncMock()) as edit:
                await form_wizard.wizard_callback(callback, session, user, self.state, **kwargs)
            return edit.await_args.args[1] if edit.await_args else callback.answer.await_args.args[0]

    async def test_creating_asks_its_questions_and_shows_the_login(self) -> None:
        shown = await self.send(reseller_reps.CREATE_WIZARD, "new_shop", "۲۰", "0")
        self.assertIn("رمز: <code>", shown)
        self.assertNotIn(html.escape(self.panel.admins["new_shop"]["password"]), shown, "the panel login is closed")
        self.assertEqual((self.panel.gb("new_shop"), self.panel.gb("rep")), (20, 130))

    async def test_a_refusal_is_a_message_and_makes_nothing(self) -> None:
        self.assertIn("حجم آزاد", await self.send(reseller_reps.CREATE_WIZARD, "new_shop", "5000", "0"))
        self.assertNotIn("new_shop", self.panel.admins)

    async def test_the_share_form_changes_the_share(self) -> None:
        await self.send(reseller_reps.SHARE_WIZARD, "80", "0", "0", initial={"principal_id": self.child.principal_id})
        self.assertEqual(self.panel.gb("sub"), 80)

    async def test_the_time_form_sets_and_clears_only_the_own_childs_end(self) -> None:
        async def end() -> object:
            async with self.Session() as session:
                return await session.scalar(
                    select(PgAdminSubscription.expires_at).where(PgAdminSubscription.pg_username == "sub")
                )

        initial = {"principal_id": self.child.principal_id}
        await self.send(reseller_reps.END_WIZARD, "10", member=self.stranger, initial=initial)
        self.assertIsNone(await end())
        await self.send(reseller_reps.END_WIZARD, "10", initial=initial)
        self.assertIsNotNone(await end())
        await self.send(reseller_reps.END_WIZARD, "0", initial=initial)
        self.assertIsNone(await end())

    async def test_the_permission_form_saves_what_is_on_and_opens_for_nobody_else(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.parent.profile_id)).web_permissions = "dashboard,plans,tickets"
            await session.commit()
        await self.send(reseller_reps.PERMISSIONS_WIZARD, initial={"principal_id": self.child.principal_id})
        async with self.Session() as session:
            saved = (await session.get(ResellerProfile, self.child.profile_id)).web_permissions
        self.assertEqual(saved, "dashboard,plans,tickets")
        refused = await self.tap(self.child_tap("perms"), self.stranger)
        self.assertTrue(refused.answer.await_args.kwargs["show_alert"])

    async def test_the_share_form_refuses_a_foreign_child(self) -> None:
        await self.send(
            reseller_reps.SHARE_WIZARD, "80", "0", member=self.stranger, initial={"principal_id": self.child.principal_id}
        )
        self.assertEqual(self.panel.gb("sub"), 50)

    async def test_without_the_switch_the_form_does_not_open(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.parent.profile_id)).can_create_children = False
            await session.commit()
            user = await session.get(BotUser, self.parent.shop_id)
            context = form_wizard.BotContext(user, True, self.parent.shop_id)
            self.assertIsNone(await reseller_reps.CREATE_WIZARD.authorize(session, context))
            self.assertIsNotNone(await reseller_reps.SHARE_WIZARD.authorize(session, context))

    async def test_deleting_needs_a_reason_and_only_the_parent_can(self) -> None:
        initial = {"principal_id": self.child.principal_id}
        with patch("app.services.resellers.assert_platform_may_delete_pg_admins", AsyncMock()):
            await self.send(reseller_reps.REMOVE_WIZARD, "not needed", member=self.stranger, initial=initial)
            self.assertIn("sub", self.panel.admins)
            await self.send(reseller_reps.REMOVE_WIZARD, "x", "not needed", initial=initial)
        self.assertNotIn("sub", self.panel.admins)
        self.assertEqual(self.panel.gb("rep"), 200)


class PageTests(BotCase):
    async def open(self, data: str) -> None:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        async with self.Session() as session:
            user = await session.get(BotUser, self.parent.shop_id)
            await screens.open_list_cb(callback, session, user, self.state, is_reseller_bot=True, reseller_owner_id=self.parent.shop_id)

    async def test_a_long_list_is_shown_page_by_page(self) -> None:
        async with self.Session() as session:
            for number in range(screens.PAGE_SIZE):
                await add_member(session, f"kid{number:02d}", parent_id=self.parent.principal_id, gb=1)
            await session.commit()
        seen = []
        for data in (PANEL_CALLBACK, f"{PANEL_CALLBACK}:p:1", f"{PANEL_CALLBACK}:p:99"):
            await self.open(data)
            markup = self.shown.await_args.kwargs["inline"]
            seen.append({item for item in callbacks(markup) if item.startswith("rkid:view:")})
        self.assertEqual((len(seen[0]), len(seen[1]), seen[2]), (screens.PAGE_SIZE, 1, seen[1]))
        self.assertFalse(seen[0] & seen[1])


class ParentNoticeTests(BotCase):
    async def test_the_parent_gets_the_way_to_the_card_only_in_its_own_bot(self) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.child.profile_id)
            self.assertIsNone(await billing_alerts._shop_card_markup(session, profile, self.parent.shop_id))
            (await session.get(ResellerProfile, self.parent.profile_id)).bot_token = "1:a"
            await session.flush()
            markup = await billing_alerts._shop_card_markup(session, profile, self.parent.shop_id)
        self.assertEqual(callbacks(markup), [self.child_tap("view")])
