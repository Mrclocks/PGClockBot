"""What the web panel says and does about representatives is in the bots too."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import delete

from app.bot import form_wizard
from app.bot.handlers import account_hold_bot, admin, representative_check_bot as check, reseller_panel_access_bot as access
from app.bot.handlers import reseller_reps, sub_representative_volume_bot as volume, sub_representatives_bot as screens
from app.db.models import BotUser, OrgPrincipal, PgAdminSubscription, ResellerProfile
from app.services.pasarguard import PasarGuardError
from app.services.representative_warnings import risky_roles
from app.services.resellers import format_reseller_access_card
from tests.test_representative_warnings import RISKY
from tests.test_sub_representatives_bot import BotCase, callbacks


class OwnerCase(BotCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.edit = AsyncMock()
        for patcher in (
            patch.object(access, "safe_edit_text", self.edit), patch.object(check, "safe_edit_text", self.edit),
            patch.object(check, "get_pg", return_value=self.panel),
            patch("app.services.representative_access.get_pg", return_value=self.panel, create=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def press(self, handler, data: str, *, owner: bool = True) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        async with self.Session() as session:
            with (
                patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=owner)),
                patch("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=owner)),
            ):
                await handler(callback, session=session, db_user=SimpleNamespace(
                    id=1, telegram_id=5, role="user", username=None,
                ))
        return callback

    def shown_text(self) -> str:
        return self.edit.await_args.args[1]

    def buttons(self) -> list[str]:
        return callbacks(self.edit.await_args.kwargs["reply_markup"])


class PanelAccessTests(OwnerCase):
    def link(self, tail: str = "", shop_id: int | None = None) -> str:
        return f"{access.PREFIX}:{shop_id or self.parent.shop_id}{tail}"

    async def profile(self) -> ResellerProfile:
        async with self.Session() as session:
            return await session.get(ResellerProfile, self.parent.profile_id)

    async def test_looking_and_asking_change_nothing(self) -> None:
        await self.press(access.open_access, self.link())
        self.assertIn(self.link(":login:ask"), self.buttons())
        await self.press(access.ask_close, self.link(":login:ask"))
        self.assertIn(self.link(":login:off"), self.buttons())
        self.assertEqual(self.panel.writes, [])

    async def test_closing_the_login_keeps_the_pages_and_repeats_safely(self) -> None:
        await self.press(access.set_access, self.link(":login:off"))
        writes = [w for w in self.panel.writes if w[0] == "rep"]
        await self.press(access.set_access, self.link(":login:off"))
        profile = await self.profile()
        self.assertEqual((profile.allow_pg_panel_access, profile.pg_login_allowed), (True, False))
        self.assertEqual(([w for w in self.panel.writes if w[0] == "rep"], list(writes[0][1])), (writes, ["password"]))

    async def test_opening_the_login_says_a_new_password_is_needed(self) -> None:
        await self.press(access.set_access, self.link(":login:off"))
        await self.press(access.set_access, self.link(":login:on"))
        self.assertTrue((await self.profile()).pg_login_allowed)
        self.assertIn("رمز تازه", self.shown_text())

    async def test_an_unconfirmed_password_can_be_repeated(self) -> None:
        self.panel.refuse["rep"] = PasarGuardError("timeout")
        await self.press(access.set_access, self.link(":login:off"))
        self.assertIn(self.link(":retry"), self.buttons())
        self.panel.refuse.clear()
        await self.press(access.retry_rotation, self.link(":retry"))
        self.assertIsNone((await self.profile()).pg_password_rotation_enc)

    async def test_only_the_owner_and_only_a_representative(self) -> None:
        await self.press(access.set_access, self.link(":login:off"), owner=False)
        callback = await self.press(access.set_access, self.link(":login:off", 999_999))
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.assertTrue((await self.profile()).pg_login_allowed is not False)
        self.assertEqual(self.panel.writes, [])


class CheckTests(OwnerCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel.roles[9] = dict(RISKY)
        self.panel.admins["rep"]["role"] = dict(self.panel.roles[9])

    async def risky(self) -> list:
        async with self.Session() as session:
            return await risky_roles(session, await self.panel.get_admins(), await self.panel.get_admin_roles_with_limits())

    async def test_a_risky_role_is_shown_and_made_safe_after_a_question(self) -> None:
        await self.press(check.open_check, check.CHECK_CALLBACK)
        self.assertIn("seller", self.shown_text())
        self.assertIn(f"{check.CHECK_CALLBACK}:ask:9", self.buttons())
        await self.press(check.ask_make_safe, f"{check.CHECK_CALLBACK}:ask:9")
        self.assertEqual(len(await self.risky()), 1)
        await self.press(check.change_roles, f"{check.CHECK_CALLBACK}:fix:9")
        self.assertEqual(await self.risky(), [])

    async def test_nobody_but_the_owner_changes_a_role(self) -> None:
        await self.press(check.change_roles, f"{check.CHECK_CALLBACK}:fix:9", owner=False)
        self.assertEqual(len(await self.risky()), 1)

    async def test_a_silent_panel_is_said_not_called_fine(self) -> None:
        with patch.object(self.panel, "get_admins", AsyncMock(side_effect=PasarGuardError("timeout"))):
            await self.press(check.open_check, check.CHECK_CALLBACK)
        self.assertIn(check.PANEL_SILENT, self.shown_text())
        self.assertNotIn(check.ALL_GOOD, self.shown_text())


class OwnerVolumeTests(OwnerCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for patcher in (
            patch.object(volume, "safe_edit_text", self.edit), patch.object(form_wizard, "safe_edit_text", self.edit),
            patch.object(form_wizard, "ask_text", AsyncMock()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def tap_volume(self, action: str, *, member=None, owner: bool = True) -> MagicMock:
        async def handler(callback, **kwargs):
            await volume.child_volume(callback, state=self.state, **kwargs)

        pid = (member or self.child).principal_id
        return await self.press(handler, f"{volume.CHILD_VOLUME_PREFIX}:{action}:{pid}", owner=owner)

    async def fill_form(self, *values: str, owner: bool = True, shop_bot: bool = False) -> None:
        """Type the answers and confirm, as the platform owner or as somebody who is not."""
        user = SimpleNamespace(id=1, telegram_id=5, role="user", username=None)
        is_owner = AsyncMock(side_effect=lambda _s, _u, *, is_reseller_bot=False: owner and not is_reseller_bot)
        async with self.Session() as session:
            with (
                patch.object(volume, "is_bot_owner_principal", is_owner),
                patch.object(volume, "platform_can_manage_representatives", AsyncMock(return_value=True)),
            ):
                for value in values:
                    message = MagicMock(text=value, answer=AsyncMock(), delete=AsyncMock())
                    await form_wizard.wizard_input(message, session, user, self.state, is_reseller_bot=shop_bot)
                callback = MagicMock(data="wz:kidown:ok", answer=AsyncMock(), message=MagicMock())
                await form_wizard.wizard_callback(callback, session, user, self.state, is_reseller_bot=shop_bot)

    async def test_the_owner_changes_the_volume_out_of_the_parents_package(self) -> None:
        await self.tap_volume("view")
        self.assertIn(f"adm:kid:go:{self.child.principal_id}", self.buttons())
        await self.tap_volume("go")
        await self.fill_form("80", "0", "0")  # the volume, only this period, the cap
        self.assertEqual((self.panel.gb("sub"), self.panel.gb("rep")), (80, 120))

    async def test_nobody_else_gets_through_the_form(self) -> None:
        await self.tap_volume("go", owner=False)
        await self.fill_form("80", "0")
        for refused in ({"owner": False}, {"shop_bot": True}):
            await self.tap_volume("go")
            await self.fill_form("80", "0", **refused)
        self.assertEqual((self.panel.gb("sub"), self.panel.writes), (50, []))

    async def test_only_a_sub_representative_has_this_screen(self) -> None:
        for action in ("view", "go", "back"):
            callback = await self.tap_volume(action, member=self.parent)
            self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.assertEqual(self.panel.writes, [])

    async def test_unsold_volume_goes_back_only_after_the_question(self) -> None:
        await self.tap_volume("askback")
        self.assertEqual(self.panel.writes, [])
        await self.tap_volume("back")
        self.assertLess(self.panel.gb("sub"), 50)

    async def test_the_owner_limits_the_groups(self) -> None:
        await self.tap_volume("groups")
        user = SimpleNamespace(id=1, telegram_id=5, role="user", username=None)
        async with self.Session() as session:
            with (
                patch.object(volume, "is_bot_owner_principal", AsyncMock(return_value=True)),
                patch.object(volume, "platform_can_manage_representatives", AsyncMock(return_value=True)),
            ):
                for data in ("wz:kidogrp:t:1", "wz:kidogrp:d", "wz:kidogrp:ok"):
                    callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
                    await form_wizard.wizard_callback(callback, session, user, self.state)
        self.assertEqual(self.panel.allowed("sub"), [1])

    async def test_one_without_a_cap_is_offered_on_the_check_screen_and_asked_first(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.child.profile_id)).shares_parent_package = False
            await session.execute(delete(PgAdminSubscription).where(PgAdminSubscription.pg_username == "sub"))
            await session.commit()
        await self.press(check.open_check, check.CHECK_CALLBACK)
        self.assertIn(f"adm:kid:view:{self.child.principal_id}", self.buttons())
        await self.tap_volume("view")
        self.assertNotIn(f"adm:kid:go:{self.child.principal_id}", self.buttons())
        await self.tap_volume("ask")
        self.assertIn("بالادست", self.shown_text())
        self.assertIn(f"adm:kid:go:{self.child.principal_id}", self.buttons())

    async def test_the_card_has_the_button_only_for_a_sub_representative(self) -> None:
        async with self.Session() as session:
            for member, expected in ((self.child, True), (self.parent, False)):
                _text, markup = await admin._reseller_card(session, await session.get(BotUser, member.shop_id))
                self.assertEqual(f"adm:kid:view:{member.principal_id}" in callbacks(markup), expected)


class ShopBotTests(BotCase):
    async def earlier(self, **values: object) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.child.profile_id)
            for key, value in values.items():
                setattr(profile, key, value)
            await session.commit()

    async def test_an_earlier_one_is_asked_before_its_kind_changes(self) -> None:
        for values, word in (({"shares_parent_package": False}, "بالادست"), ({"billing_mode": "payg"}, "برای همیشه")):
            with self.subTest(word=word):
                await self.earlier(**values)
                await self.tap(self.child_tap("view"))
                self.assertIn(word, self.text())
                shown = callbacks(self.shown.await_args.kwargs["inline"])
                self.assertNotIn(self.child_tap("share"), shown)
                await self.tap(self.child_tap("ask_share"))
                self.assertIn(word, self.text())
                self.assertIn(self.child_tap("share"), callbacks(self.shown.await_args.kwargs["inline"]))

    async def test_the_list_shows_the_package_and_what_was_given(self) -> None:
        async with self.Session() as session:
            user = await session.get(BotUser, self.parent.shop_id)
            await screens.open_sub_representatives(
                MagicMock(), session, user, None, is_reseller_bot=True, reseller_owner_id=self.parent.shop_id
            )
        for amount in ("200 گیگ", "50 گیگ", "150 گیگ"):
            self.assertIn(amount, self.text())

    async def test_the_forms_say_what_can_be_given_now(self) -> None:
        async with self.Session() as session:
            user = await session.get(BotUser, self.parent.shop_id)
            staff = await reseller_reps.child_staff(session, form_wizard.BotContext(user, True, self.parent.shop_id))
            new = await reseller_reps.CREATE_WIZARD.load_intro(session, staff, {})
            change = await reseller_reps.SHARE_WIZARD.load_intro(session, staff, {"principal_id": self.child.principal_id})
            foreign = await reseller_reps.SHARE_WIZARD.load_intro(
                session, staff, {"principal_id": self.stranger.principal_id}
            )
            self.panel.unreadable.add("rep")
            silent = await reseller_reps.CREATE_WIZARD.load_intro(session, staff, {})
        self.assertIn("149 گیگ", new, "one gigabyte stays with the parent")
        self.assertIn("199 گیگ", change)
        self.assertEqual((foreign, silent), ("", ""))

    async def test_the_full_turn_off_opens_from_the_card_and_leads_back(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.parent.profile_id)).web_permissions = "accounts_disable"
            (await session.get(ResellerProfile, self.parent.profile_id)).bot_permissions = "accounts_disable"
            await session.commit()
            await self.tap(self.child_tap("view"))
            data = f"{account_hold_bot.PREFIX}:s:{self.child.shop_id}"
            self.assertIn(data, callbacks(self.shown.await_args.kwargs["inline"]))
            callback = MagicMock(data=data, answer=AsyncMock())
            callback.message.edit_text = AsyncMock()
            await account_hold_bot.ahb_show(
                callback, session, await session.get(BotUser, self.parent.shop_id),
                is_reseller_bot=True, reseller_owner_id=self.parent.shop_id,
            )
            stranger = MagicMock(data=data, answer=AsyncMock(), message=MagicMock(edit_text=AsyncMock()))
            await account_hold_bot.ahb_show(
                stranger, session, await session.get(BotUser, self.stranger.shop_id),
                is_reseller_bot=True, reseller_owner_id=self.stranger.shop_id,
            )
            stranger.message.edit_text.assert_not_awaited()
        self.assertIn("res:cp", callbacks(callback.message.edit_text.await_args.kwargs["reply_markup"]))

    async def test_a_sub_representative_sees_its_share_on_its_account(self) -> None:
        async with self.Session() as session:
            child = await format_reseller_access_card(session, await session.get(ResellerProfile, self.child.profile_id))
            parent = await format_reseller_access_card(session, await session.get(ResellerProfile, self.parent.profile_id))
        self.assertIn("مانده برای فروش", child)
        self.assertIn("50 گیگ", child)
        self.assertNotIn("مانده برای فروش", parent)

    async def test_the_account_names_pasarguard_only_while_its_login_is_open(self) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            profile.web_username = "rep"
            self.assertIn("پاسارگارد", await format_reseller_access_card(session, profile))
            profile.pg_login_allowed = False
            self.assertNotIn("پاسارگارد", await format_reseller_access_card(session, profile))
            self.assertIsNotNone(await session.get(OrgPrincipal, self.parent.principal_id))
