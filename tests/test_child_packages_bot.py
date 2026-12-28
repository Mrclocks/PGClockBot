"""Shop-bot screens for the packages of sub-representatives: list, forms, creation from a package and renewal."""

from __future__ import annotations

import html
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select

from app.bot import form_wizard
from app.bot.handlers import child_packages_bot as screens
from app.bot.handlers import reseller_reps, sub_representatives_bot
from app.bot.handlers.child_packages_bot import EDIT_WIZARD, NEW_WIZARD
from app.db.models import BotUser, ChildPackage, PgAdminSubscription, PlanCategory
from tests.representative_family import Member
from tests.test_sub_representatives_bot import BotCase, callbacks


class PackagesCase(BotCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for patcher in (
            patch("app.services.child_packages.get_pg", return_value=self.panel),
            patch.object(screens, "present_nav_panel", self.shown),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def press(self, data: str, member: Member | None = None, *, shop_bot: bool = True) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        member = member or self.parent
        async with self.Session() as session:
            user = await session.get(BotUser, member.shop_id)
            await screens.child_packages_cb(
                callback, session, user, self.state, is_reseller_bot=shop_bot, reseller_owner_id=member.shop_id
            )
        return callback

    async def fill(self, wizard: form_wizard.Wizard, answers: dict[str, Any], *, initial: dict | None = None) -> str:
        """Answer the questions by field: typed text, the start of a button's label, or the switches to flip."""
        self.asked: list[str] = []
        self.summary = ""
        async with self.Session() as session:
            user = await session.get(BotUser, self.parent.shop_id)
            kwargs = {"is_reseller_bot": True, "reseller_owner_id": self.parent.shop_id}
            staff = await wizard.authorize(session, form_wizard.BotContext(user, True, self.parent.shop_id))

            async def tap(data: str) -> tuple[MagicMock, AsyncMock]:
                callback = MagicMock(data=f"wz:{wizard.key}:{data}", answer=AsyncMock(), message=MagicMock())
                with patch.object(form_wizard, "safe_edit_text", AsyncMock()) as edit:
                    await form_wizard.wizard_callback(callback, session, user, self.state, **kwargs)
                if edit.await_args:
                    self.summary = edit.await_args.args[1]
                return callback, edit

            with patch.object(form_wizard, "ask_text", AsyncMock()) as asked:
                await form_wizard.start_wizard(MagicMock(), self.state, session, wizard=wizard, actor=staff, initial=initial)
                while (step := await self._open_step(wizard)) is not None:
                    self.asked.append(step.field)
                    answer = answers.get(step.field)
                    if step.parse is not None:
                        message = MagicMock(text=answer, answer=AsyncMock())
                        await form_wizard.wizard_input(message, session, user, self.state, **kwargs)
                        if len(self.asked) > 1 and self.asked[-1] == self.asked[-2]:
                            return str(message.answer.await_args)
                        if message.answer.await_args:
                            self.summary = message.answer.await_args.args[0]
                        continue
                    rows = asked.await_args.kwargs["extra_inline"].inline_keyboard
                    buttons = [b for row in rows for b in row]
                    if step.multi:
                        for flip in answer or ():
                            await tap(next(b for b in buttons if flip in b.text).callback_data.split(":", 2)[2])
                        await tap("d")
                    else:
                        await tap(next(b for b in buttons if b.text.startswith(answer)).callback_data.split(":", 2)[2])
            callback, edit = await tap("ok")
            return edit.await_args.args[1] if edit.await_args else callback.answer.await_args.args[0]

    async def _open_step(self, wizard: form_wizard.Wizard) -> form_wizard.Step | None:
        index = (await self.state.get_data())[form_wizard.STATE_KEY]["step"]
        return wizard.steps[index] if index < len(wizard.steps) else None

    async def add(self, member: Member | None = None, **fields: Any) -> int:
        async with self.Session() as session:
            package = ChildPackage(
                owner_shop_id=(member or self.parent).shop_id, **{"name": "نقره‌ای", "gb": 20, "duration_days": 30, "price": 1000, **fields}
            )
            session.add(package)
            await session.commit()
            return int(package.id)

    async def package(self, package_id: int) -> ChildPackage | None:
        async with self.Session() as session:
            return await session.get(ChildPackage, package_id)

    async def subscription(self, name: str) -> PgAdminSubscription:
        async with self.Session() as session:
            return await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == name))


class ScreenTests(PackagesCase):
    async def test_the_list_and_the_card_show_the_package_safely(self) -> None:
        package_id = await self.add(name="<b>طلایی", is_active=False)
        await self.press("rkpk")
        self.assertIn("&lt;b&gt;طلایی", self.text())
        self.assertIn("خاموش", self.text())
        self.assertIn(f"rkpk:view:{package_id}", callbacks(self.shown.await_args.kwargs["inline"]))
        await self.press(f"rkpk:view:{package_id}")
        self.assertIn("20 گیگ", self.text())

    async def test_both_plan_lists_have_the_tabs_of_the_other(self) -> None:
        from app.bot.handlers.reply_nav import open_reseller_plans_hub

        await self.press("rkpk")
        first = self.shown.await_args.kwargs["inline"].inline_keyboard[0]
        self.assertEqual([b.callback_data for b in first], ["res:plans", "rkpk"])
        for member, tabs in ((self.parent, ["res:plans", "rkpk"]), (self.child, [])):
            shown = AsyncMock()
            async with self.Session() as session:
                user = await session.get(BotUser, member.shop_id)
                with patch("app.bot.nav_inline.present_nav_panel", shown):
                    await open_reseller_plans_hub(
                        MagicMock(answer=AsyncMock()), session, user, self.state, is_reseller_bot=True, reseller_owner_id=member.shop_id
                    )
            row = shown.await_args.kwargs["inline"].inline_keyboard[0]
            self.assertEqual([b.callback_data for b in row if b.callback_data in ("res:plans", "rkpk")], tabs)

    async def test_switching_and_deleting(self) -> None:
        package_id = await self.add()
        await self.press(f"rkpk:off:{package_id}")
        self.assertFalse((await self.package(package_id)).is_active)
        await self.press(f"rkpk:on:{package_id}")
        self.assertTrue((await self.package(package_id)).is_active)
        await self.press(f"rkpk:askdel:{package_id}")
        self.assertIsNotNone(await self.package(package_id))
        await self.press(f"rkpk:delete:{package_id}")
        self.assertIsNone(await self.package(package_id))

    async def test_nobody_else_reaches_a_package(self) -> None:
        package_id = await self.add()
        for action in ("view", "edit", "off", "askdel", "delete"):
            for member, shop_bot in ((self.stranger, True), (self.child, True), (self.parent, False)):
                with self.subTest(action=action, member=member.pg_username, shop_bot=shop_bot):
                    callback = await self.press(f"rkpk:{action}:{package_id}", member, shop_bot=shop_bot)
                    self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.shown.assert_not_awaited()
        self.assertTrue((await self.package(package_id)).is_active)

    async def test_the_categories_button_needs_the_right_to_change_them(self) -> None:
        opener = "pcm:cat:in:children"
        page = screens.page_of([], 0, 10)
        self.assertIn(opener, callbacks(screens.list_markup(page, may_sort=True)))
        self.assertNotIn(opener, callbacks(screens.list_markup(page, may_sort=False)))


class PackageFormTests(PackagesCase):
    ANSWERS = {"name": "برنزی", "gb": "۱۰", "users": "5", "duration_days": "30", "price": "50000"}

    async def _only(self) -> ChildPackage:
        async with self.Session() as session:
            return (await session.scalars(select(ChildPackage))).one()

    async def test_a_new_package_is_saved_with_what_was_answered(self) -> None:
        self.assertIn("برنزی", await self.fill(NEW_WIZARD, self.ANSWERS))
        saved = await self._only()
        self.assertEqual(
            (saved.owner_shop_id, saved.name, saved.gb, saved.users, saved.duration_days, saved.price, saved.category_id),
            (self.parent.shop_id, "برنزی", 10, 5, 30, 50_000, None),
        )
        self.assertNotIn("category_id", self.asked, "there is no category to choose")

    async def test_a_category_is_one_of_the_representatives_own(self) -> None:
        async with self.Session() as session:
            for shop, name in ((self.parent, "ماهانه"), (self.stranger, "بیگانه")):
                session.add(PlanCategory(name=name, audience="children", owner_reseller_id=shop.shop_id, is_active=True))
            await session.commit()
        await self.fill(NEW_WIZARD, {**self.ANSWERS, "category_id": "ماهانه"})
        async with self.Session() as session:
            category = await session.get(PlanCategory, (await self._only()).category_id)
            self.assertEqual(category.owner_reseller_id, self.parent.shop_id)
            foreign = await session.scalar(select(PlanCategory.id).where(PlanCategory.name == "بیگانه"))
            user = await session.get(BotUser, self.parent.shop_id)
            staff = await NEW_WIZARD.authorize(session, form_wizard.BotContext(user, True, self.parent.shop_id))
            with self.assertRaises(ValueError):
                await NEW_WIZARD.submit(session, staff, {"name": "x", "gb": 1, "category_id": str(foreign)})

    async def test_an_edit_changes_only_the_chosen_part(self) -> None:
        package_id = await self.add(description="قدیمی", permissions="dashboard,plans", users=3)
        await self.fill(EDIT_WIZARD, {"field": "حجم", "gb": "75"}, initial={"package_id": package_id})
        self.assertEqual(self.asked, ["field", "gb"])
        await self.fill(EDIT_WIZARD, {"field": "توضیح", "description": "-"}, initial={"package_id": package_id})
        saved = await self.package(package_id)
        self.assertEqual(
            (saved.gb, saved.name, saved.users, saved.permissions, saved.description), (75, "نقره‌ای", 3, "dashboard,plans", None)
        )

    async def test_an_edit_of_the_permissions_starts_from_the_saved_ones(self) -> None:
        package_id = await self.add(permissions="dashboard,plans")
        await self.fill(EDIT_WIZARD, {"field": "دسترسی"}, initial={"package_id": package_id})
        self.assertEqual((await self.package(package_id)).permissions, "dashboard,plans")

    async def test_a_foreign_package_cannot_be_edited_through_an_open_form(self) -> None:
        foreign = await self.add(self.stranger)
        shown = await self.fill(EDIT_WIZARD, {"field": "حجم", "gb": "75"}, initial={"package_id": foreign})
        self.assertIn("پیدا نشد", shown)
        self.assertEqual((await self.package(foreign)).gb, 20)


class CreationTests(PackagesCase):
    async def test_a_sub_representative_starts_from_a_package(self) -> None:
        package_id = await self.add(users=7)
        shown = await self.fill(reseller_reps.CREATE_WIZARD, {"username": "new_shop", "package": "نقره‌ای"})
        self.assertIn("رمز: <code>", shown)
        self.assertEqual(self.asked, ["username", "package"])
        sub = await self.subscription("new_shop")
        self.assertEqual((sub.child_package_id, sub.base_gb, sub.base_users), (package_id, 20, 7))
        self.assertIsNotNone(sub.expires_at)
        self.assertEqual(self.panel.gb("new_shop"), 20)

    async def test_volume_by_hand_stays_possible(self) -> None:
        await self.add()
        await self.fill(reseller_reps.CREATE_WIZARD, {"username": "new_shop", "package": "✍️", "gb": "15", "users": "0"})
        self.assertIsNone((await self.subscription("new_shop")).child_package_id)
        self.assertEqual(self.panel.gb("new_shop"), 15)


class RenewalTests(PackagesCase):
    async def renew(self) -> str:
        return await self.fill(
            sub_representatives_bot.RENEW_WIZARD, {"package": "نقره‌ای"}, initial={"principal_id": self.child.principal_id}
        )

    async def test_a_renewal_gives_the_time_and_volume_of_the_package(self) -> None:
        package_id = await self.add(gb=60)
        self.assertIn("تمدید شد", await self.renew())
        sub = await self.subscription("sub")
        self.assertEqual((sub.child_package_id, sub.base_gb, sub.renew_generation), (package_id, 60, 1))
        self.assertIsNotNone(sub.expires_at)
        await self.tap(self.child_tap("view"))
        self.assertIn("نقره‌ای", self.text())

    async def test_the_same_form_renews_once(self) -> None:
        await self.add()
        with patch.object(form_wizard, "secrets"):
            await self.renew()
        staff_form = {"principal_id": self.child.principal_id, "package": "1", "_generation": 0}
        async with self.Session() as session:
            user = await session.get(BotUser, self.parent.shop_id)
            wizard = sub_representatives_bot.RENEW_WIZARD
            staff = await wizard.authorize(session, form_wizard.BotContext(user, True, self.parent.shop_id))
            with self.assertRaises(ValueError):
                await wizard.submit(session, staff, staff_form)
        self.assertEqual((await self.subscription("sub")).renew_generation, 1)

    async def test_without_a_package_the_form_says_what_to_do_first(self) -> None:
        callback = await self.tap(self.child_tap("renew"))
        self.assertIn("پلن‌های زیرمجموعه", callback.answer.await_args.args[0])
        refused = await self.tap(self.child_tap("renew"), self.stranger)
        self.assertTrue(refused.answer.await_args.kwargs["show_alert"])

    async def test_volume_for_one_period_is_saved_apart_from_the_fixed_part(self) -> None:
        await self.fill(
            reseller_reps.SHARE_WIZARD, {"gb": "50", "users": "0", "period_gb": "10"},
            initial={"principal_id": self.child.principal_id},
        )
        sub = await self.subscription("sub")
        self.assertEqual((sub.base_gb, sub.carried_gb, self.panel.gb("sub")), (50, 10, 60))
        await self.tap(self.child_tap("view"))
        self.assertIn(html.escape("فقط برای این دوره"), self.text())


# Imported only for its helpers.
del BotCase
