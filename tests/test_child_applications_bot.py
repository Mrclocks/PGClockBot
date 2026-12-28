"""The bot screens of sub-representation for sale: the customer's side and the representative's side."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.bot.handlers import child_apply_bot as buyer
from app.bot.handlers import child_requests_bot as seller
from app.bot.handlers import reseller_open_application as open_screen
from app.bot.menu_nav import build_main_reply_keyboard
from app.bot.reply_keyboards import BTN_CHILD_APPLY, BTN_CHILD_OWN, CHILD_ACTIONS, reply_action_map
from app.bot.reseller_apply_name_step import AUTO_PREFIX, ResellerApplyNameStates
from app.db.models import BotUser, PgAdminSubscription, PlanCategory
from app.services.child_applications import SALES_CLOSED
from app.services.child_packages import PackageValues
from app.services.child_sales import sales_state, save_sales
from app.services.child_sales_fields import AUTO_KEY, SELL_KEY
from app.services.child_terms import save_terms
from app.services.representative_plan_fields import CHILD_SALES_KEY
from app.services.users import set_setting
from tests.child_sales_case import FUNDS, SOLD, SalesCase
from tests.representative_family import Member


class BotSalesCase(SalesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.shown, self.pay = AsyncMock(), AsyncMock()
        for module, name, value in (
            (buyer, "present_inline_only", self.shown), (buyer, "present_order_pay", self.pay),
            (open_screen, "present_inline_only", self.shown), (open_screen, "present_order_pay", self.pay),
            (open_screen, "safe_edit_text", self.shown), (seller, "present_nav_panel", self.shown),
        ):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))

    async def tap(self, handler, data: str, user_id: int | None = None, shop: int | None = None, **more) -> MagicMock:
        self.shown.reset_mock()
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock(answer=AsyncMock()), from_user=MagicMock(id=99))
        async with self.Session() as session:
            user = await session.get(BotUser, user_id or self.buyer)
            await handler(callback, session, user, reseller_owner_id=shop or self.parent.shop_id, **more)
        return callback

    def text(self) -> str:
        args = self.shown.await_args
        return args.kwargs.get("text") or args.args[1]

    def buttons(self) -> dict[str, str]:
        kwargs = self.shown.await_args.kwargs
        markup = kwargs.get("inline") or kwargs.get("reply_markup")
        return {b.callback_data: b.text for row in markup.inline_keyboard for b in row}

    async def home(self, user_id: int | None = None, shop: int | None = None) -> None:
        await self.tap(buyer.home, buyer.HOME, user_id, shop)

    async def press(self, data: str, member: Member | None = None, *, is_shop_bot: bool = True) -> MagicMock:
        member = member or self.parent
        return await self.tap(seller.child_requests_cb, data, member.shop_id, member.shop_id, is_reseller_bot=is_shop_bot)


class BuyerTests(BotSalesCase):
    async def test_packages_show_under_their_categories(self) -> None:
        await self.home()
        self.assertEqual(list(self.buttons()), [f"resapply:plan:{self.offer}", "menu:home"])
        async with self.Session() as session:
            category = PlanCategory(name="ویژه", owner_reseller_id=self.parent.shop_id, audience="children", is_active=True)
            session.add(category)
            await session.commit()
            category_id = int(category.id)
        inside = await self.package(PackageValues(name="الف", gb=5, users=5, price=1, category_id=category_id))
        await self.home()
        self.assertEqual(list(self.buttons()), [f"resapply:cat:{category_id}", "resapply:cat:none", "menu:home"])
        await self.tap(buyer.category, f"resapply:cat:{category_id}")
        self.assertEqual(list(self.buttons()), [f"resapply:plan:{inside}", buyer.HOME])

    async def test_the_whole_way_to_the_payment(self) -> None:
        with patch.object(buyer.kb, "any_checkout_method_enabled", return_value=True):
            asked = await self.tap(buyer.child_buy, f"resapply:buy:{self.offer}", state=self.state)
        question = asked.message.answer.await_args.args[0]
        self.assertIn("پنل فروش", question)
        self.assertNotRegex(question, "نمایندگی|پاسارگارد")
        self.assertEqual(await self.state.get_state(), ResellerApplyNameStates.name.state)
        await self.tap(buyer.name_chosen, f"{AUTO_PREFIX}{self.offer}", state=self.state)
        self.assertEqual(self.pay.await_args.kwargs["reseller_owner_id"], self.parent.shop_id)
        await self.home()
        self.assertIn("هنوز پرداخت نشده", self.text())
        self.assertIn("resapply:pay", self.buttons())
        self.assertNotIn("نمایندگی", self.text())

    async def test_nothing_is_asked_when_no_payment_is_possible(self) -> None:
        with patch.object(buyer.kb, "any_checkout_method_enabled", return_value=False):
            callback = await self.tap(buyer.child_buy, f"resapply:buy:{self.offer}", state=self.state)
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.assertIsNone(await self.state.get_state())

    async def test_the_shops_terms_come_first_and_continue_the_same_request(self) -> None:
        from app.bot.handlers import terms

        async with self.Session() as session:
            await save_terms(session, await self.staff(), "پول <برنمی‌گردد>")
        with patch.object(terms, "show_terms_prompt", AsyncMock()) as prompt, \
                patch.object(buyer.kb, "any_checkout_method_enabled", return_value=True):
            data = f"resapply:buy:{self.offer}"
            from app.services.users import get_all_settings
            async with self.Session() as session:
                ui = await get_all_settings(session, reseller_id=self.parent.shop_id)
            with patch.object(buyer, "get_all_settings", AsyncMock(return_value=ui)), \
                    patch.object(terms, "get_all_settings", AsyncMock(return_value=ui)):
                await self.tap(buyer.child_buy, data, state=self.state)
                self.assertEqual(prompt.await_args.args[1].text, "پول &lt;برنمی‌گردد&gt;")
                self.assertIsNone(await self.state.get_state())
                await self.tap(terms.terms_accept, "terms:ok:buy_reseller", state=self.state, is_reseller_bot=True)
        self.assertEqual(await self.state.get_state(), ResellerApplyNameStates.name.state)

    async def test_another_shops_package_cannot_be_opened_or_bought(self) -> None:
        foreign = await self.package(SOLD, self.other)
        for handler, prefix in ((buyer.package_card, "plan"), (buyer.child_buy, "buy")):
            callback = MagicMock(data=f"resapply:{prefix}:{foreign}", answer=AsyncMock(), message=MagicMock())
            async with self.Session() as session:
                kwargs = {"db_user": await session.get(BotUser, self.buyer)} if prefix == "buy" else {}
                await handler(callback, session, state=self.state, reseller_owner_id=self.parent.shop_id, **kwargs)
            self.assertTrue(callback.answer.await_args.kwargs["show_alert"])

    async def test_a_request_in_another_shop_is_only_said_to_exist(self) -> None:
        await self.ask()
        await self.home(shop=self.other.shop_id)
        self.assertEqual((self.text(), list(self.buttons())), (open_screen.ELSEWHERE, ["menu:home"]))
        order_id = (await self.app(1000001) or await self.app(1)).order_id
        for handler, data in ((open_screen.pay_open_application, open_screen.PAY_CALLBACK),
                              (open_screen.confirm_cancel, f"{open_screen.CONFIRM_PREFIX}{order_id}")):
            more = {"state": self.state} if handler is open_screen.pay_open_application else {}
            callback = await self.tap(handler, data, shop=self.other.shop_id, is_reseller_bot=True, **more)
            self.assertEqual(callback.answer.await_args.args[0], open_screen.GONE)
        await self.tap(open_screen.confirm_cancel, f"{open_screen.CONFIRM_PREFIX}{order_id}", is_reseller_bot=True)
        await self.home()
        self.assertIn(f"resapply:plan:{self.offer}", self.buttons())

    async def test_a_sub_representative_sees_and_renews_its_own(self) -> None:
        await self.automatic()
        await self.pay_for(await self.ask(username="ali_shop"))
        await self.home()
        self.assertIn("پایه", self.text())
        self.assertIn(buyer.RENEW, self.buttons())
        with patch.object(buyer.kb, "any_checkout_method_enabled", return_value=True):
            await self.tap(buyer.renew, buyer.RENEW, state=self.state)
        self.assertIn("تمدید", (await self.renewal_title()))

    async def test_one_whose_time_is_over_is_not_called_active(self) -> None:
        await self.automatic()
        await self.pay_for(await self.ask(username="ali_shop"))
        await self.home()
        self.assertIn("فعال", self.text())
        await self.put(PgAdminSubscription, (await self.sub("ali_shop")).id, expires_at=datetime.now(timezone.utc) - timedelta(days=1))
        await self.home()
        self.assertIn("زمان تمام شده", self.text())
        self.assertIn(buyer.RENEW, self.buttons())

    async def pay_for(self, app_id: int) -> None:
        await SalesCase.pay(self, app_id)

    async def renewal_title(self) -> str:
        await self.home()
        return self.text()

    async def test_the_menu_shows_it_only_where_it_can_be_used(self) -> None:
        async def labels(shop: Member, user_id: int) -> list[str]:
            async with self.Session() as session:
                markup, _ui, _role = await build_main_reply_keyboard(
                    session, await session.get(BotUser, user_id), is_reseller_bot=True, reseller_owner_id=shop.shop_id
                )
            return [button.text for row in markup.keyboard for button in row]

        self.assertIn(BTN_CHILD_APPLY, await labels(self.parent, self.buyer))
        self.assertNotIn(BTN_CHILD_APPLY, await labels(self.other, self.buyer), "it has no package")
        self.assertNotIn(BTN_CHILD_APPLY, await labels(self.parent, self.other.shop_id), "already a representative")
        await self.automatic()
        await self.pay_for(await self.ask(username="ali_shop"))
        async with self.Session() as session:
            await set_setting(session, SELL_KEY, "0", reseller_id=self.parent.shop_id)
        own = await labels(self.parent, self.buyer)
        self.assertIn(BTN_CHILD_OWN, own, "its own stays in view")
        self.assertNotIn(BTN_CHILD_APPLY, own)
        self.assertNotIn(BTN_CHILD_APPLY, await labels(self.parent, await self.customer(777)))
        for text in (BTN_CHILD_APPLY, BTN_CHILD_OWN):
            self.assertIn(reply_action_map("user", ui={}, is_reseller_bot=True)[text], CHILD_ACTIONS)
        self.assertNotIn(BTN_CHILD_APPLY, reply_action_map("user", ui={}, is_reseller_bot=False))

    async def test_the_screens_answer_only_in_a_shops_bot(self) -> None:
        self.assertFalse(await buyer.in_shop_bot(MagicMock()))
        self.assertTrue(await buyer.in_shop_bot(MagicMock(), is_reseller_bot=True, reseller_owner_id=5))
        async with self.Session() as session:
            await set_setting(session, SELL_KEY, "0", reseller_id=self.parent.shop_id)
        await self.home()
        self.assertIn(SALES_CLOSED, self.text())


class SellerTests(BotSalesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.request = await self.ask(username="ali_shop")
        await SalesCase.pay(self, self.request)

    async def test_the_representative_sees_and_approves_it(self) -> None:
        await self.press("srq")
        self.assertIn(f"srq:v:{self.request}", self.buttons())
        await self.press(f"srq:v:{self.request}")
        self.assertIn("ali_shop", self.text())
        await self.press(f"srq:ok:{self.request}")
        yes = next(data for data in self.buttons() if data.startswith("srq:oky"))
        await self.press(yes)
        self.assertIn(seller.APPROVED, self.text())
        self.assertEqual((await self.shop_of()).pg_admin_username, "ali_shop")

    async def test_rejecting_returns_the_money(self) -> None:
        await self.press(f"srq:no:{self.request}")
        await self.press(f"srq:noy:{self.request}")
        self.assertIn("برگشت", self.text())
        self.assertEqual(await self.funds(), FUNDS)

    async def test_another_representative_or_the_platforms_bot_reaches_nothing(self) -> None:
        for data in (f"srq:v:{self.request}", f"srq:oky:{self.request}:0", f"srq:noy:{self.request}"):
            callback = await self.press(data, self.other)
            self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
            callback = await self.press(data, is_shop_bot=False)
            self.assertEqual(callback.answer.await_args.args[0], seller.NO_ACCESS)
        await self.press("srq", self.other)
        self.assertIn(seller.EMPTY, self.text())
        self.assertEqual((await self.app(self.request)).status, "awaiting_approval")

    async def test_a_customer_cannot_use_the_representatives_buttons(self) -> None:
        callback = await self.tap(seller.child_requests_cb, f"srq:oky:{self.request}:0", is_reseller_bot=True)
        self.assertEqual(callback.answer.await_args.args[0], seller.NO_ACCESS)

    async def test_hostile_names_are_escaped(self) -> None:
        await self.put(BotUser, self.buyer, full_name="<b>x</b>")
        for data in ("srq", f"srq:v:{self.request}"):
            await self.press(data)
            self.assertNotIn("<b>x</b>", self.text())

    async def test_settings_are_switched_in_place_or_picked(self) -> None:
        await self.press("srs:1")
        self.assertIn("خودکار", self.buttons()["srs:1"])
        await self.press("srs:2")
        self.assertIn("srs:2:7", self.buttons())
        await self.press("srs:2:7")
        async with self.Session() as session:
            state = await sales_state(session, await self.staff())
        self.assertEqual((state.values[AUTO_KEY], state.values["child_end_warn_days"]), ("1", "7"))
        callback = await self.press("srs:2:9")
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])

    async def test_the_bot_says_in_its_own_words_that_the_owner_has_not_opened_it(self) -> None:
        async with self.Session() as session:
            await set_setting(session, CHILD_SALES_KEY, "0", reseller_id=0)
            await set_setting(session, SELL_KEY, "0", reseller_id=self.parent.shop_id)
        callback = await self.press("srs:0")
        self.assertEqual(callback.answer.await_args.args[0], seller.NOT_ALLOWED_YET)

    async def test_terms_are_saved_escaped_and_cleared(self) -> None:
        async with self.Session() as session:
            staff = await self.staff()
            self.assertEqual((await save_terms(session, staff, " <a> ")).text, "<a>")
            self.assertEqual((await save_sales(session, staff, {AUTO_KEY: "0"})).terms.text, "<a>")
            self.assertEqual((await save_terms(session, staff, "")).text, "")
            with self.assertRaises(ValueError):
                await save_terms(session, staff, "x" * 3001)

    async def test_the_terms_screen_switches_in_place_and_is_only_the_representatives(self) -> None:
        from app.bot.handlers import child_terms_bot as screen

        async def press(data: str, member: Member) -> MagicMock:
            with patch.object(screen, "present_nav_panel", self.shown):
                return await self.tap(screen.child_terms_cb, data, member.shop_id, member.shop_id, is_reseller_bot=True)

        async with self.Session() as session:
            await save_terms(session, await self.staff(), "متن <ب>", button="قبول")
        await self.press("srs")
        self.assertIn(screen.TERMS_CALLBACK, self.buttons())
        await press(screen.SWITCH, self.parent)
        self.assertIn("خاموش", self.buttons()[screen.SWITCH])
        self.assertIn("متن &lt;ب&gt;", self.text())
        await press(screen.AGAIN, self.parent)
        await press(screen.TERMS_CALLBACK, self.other)
        self.assertIn(screen.NO_TEXT, self.text())
        async with self.Session() as session:
            terms = (await sales_state(session, await self.staff())).terms
        self.assertEqual((terms.is_on, terms.text, terms.button, terms.asks_again), (False, "متن <ب>", "قبول", False))
        self.shown.reset_mock()
        with patch.object(screen, "child_manager", AsyncMock(return_value=None)):
            callback = await press(screen.SWITCH, self.parent)
        self.assertEqual(callback.answer.await_args.args[0], screen.NO_ACCESS)

    async def test_the_customer_is_asked_with_the_shops_own_button(self) -> None:
        from app.services.terms import build_prompt
        from app.services.users import get_all_settings

        async with self.Session() as session:
            await save_terms(session, await self.staff(), "قانون", button="  قبول \n دارم ")
            prompt = build_prompt(await get_all_settings(session, reseller_id=self.parent.shop_id), "buy_reseller")
            self.assertEqual((prompt.text, prompt.btn_label), ("قانون", "قبول دارم"))
            await save_terms(session, await self.staff(), is_on=False)
            self.assertIsNone(build_prompt(await get_all_settings(session, reseller_id=self.parent.shop_id), "buy_reseller"))
            with self.assertRaises(ValueError):
                await save_terms(session, await self.staff(), button="x" * 65)


