"""The owner moving a representative to another package: who may, what it costs, what changes and what is refused."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from sqlalchemy import func, select

from app.api.owner_package_pages import BAD_FORM, package_door, register_owner_package_pages
from app.bot.handlers import owner_package_bot as bot
from app.db.models import BotUser, Order, Payment, ResellerPlan, ResellerProfile
from app.services.billing import GB
from app.services.orders import fulfill_paid_order
from app.services.owner_package_change import (
    OWNER_ONLY,
    ROLE_NOT_SET,
    WAY_CLOSED,
    WAY_RENEW,
    change_package,
    owner_change_view,
)
from app.services.owner_package_invoice import (
    NO_INVOICE_FOR_FRESH,
    NO_TELEGRAM,
    PAY_FREE,
    PAY_INVOICE,
    PAY_WALLET,
    settle_change,
)
from app.services.package_offers import WAY_DIFFERENCE, WAY_FRESH
from app.services.package_upgrade import PRICE_CHANGED
from app.services.pasarguard import PasarGuardError
from app.services.representative_shares import Share
from app.services.reseller_package import NEEDS_SUPPORT, STALE_PAGE, renew_package
from app.services.reseller_package_orders import (
    STOPPED_MIDWAY,
    chosen_by_owner,
    create_package_order,
    format_note,
    parse_note,
    pays_difference,
)
from tests.test_package_fit import BIG, CURRENT, SMALL
from tests.test_package_upgrade import UpgradeCase

OWNER = {"role": "admin", "username": "owner", "org_depth": 0, "org_principal_id": 1}
OTHERS = ({"role": "admin", "username": "x"}, {"role": "reseller", "reseller_id": 1, "username": "rep"}, {})
NOTICE = "app.services.owner_package_notice.notify_reseller"


class OwnerCase(UpgradeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        notice = patch(NOTICE, AsyncMock(return_value=True))
        self.notice = notice.start()
        self.addCleanup(notice.stop)

    async def edit(self, model: type, key: int, **values: object) -> None:
        async with self.Session() as session:
            row = await session.get(model, key)
            for name, value in values.items():
                setattr(row, name, value)
            await session.commit()

    async def with_shop(self, call, **values):
        async with self.Session() as session:
            return await call(
                session, user=await session.get(BotUser, self.parent.shop_id),
                profile=await session.get(ResellerProfile, self.parent.profile_id), **values,
            )

    async def change(self, plan_id: int = BIG, way: str = WAY_DIFFERENCE, *, generation: int = 0, charge: bool = False, agreed=None) -> dict:
        return await self.with_shop(
            change_package, plan_id=plan_id, generation=generation, way=way, charge_wallet=charge, agreed_amount=agreed,
        )

    async def settle(self, payment: str, *, plan_id: int = BIG, way: str = WAY_DIFFERENCE, amount: int = 300) -> str:
        return await self.with_shop(
            settle_change, plan_id=plan_id, generation=0, way=way, payment=payment, agreed_amount=amount,
        )

    async def view(self):
        async with self.Session() as session:
            return await owner_change_view(session, await session.get(ResellerProfile, self.parent.profile_id))

    async def ways(self, plan_id: int) -> dict[str, int]:
        return {one.way: one.amount for one in (await self.view()).choice(plan_id).ways}

    async def profile(self) -> ResellerProfile:
        async with self.Session() as session:
            return await session.get(ResellerProfile, self.parent.profile_id)

    def without_children(self) -> None:
        for name in ("owner_package_change", "package_upgrade"):
            child = patch(f"app.services.{name}.child_admins_of", AsyncMock(return_value=[]))
            child.start()
            self.addCleanup(child.stop)


class PriceTests(OwnerCase):
    async def test_every_way_has_its_price_and_the_current_package_is_left_out(self) -> None:
        self.assertEqual(await self.ways(BIG), {WAY_DIFFERENCE: 300, WAY_FRESH: 334, WAY_RENEW: 400})
        await self.set_share(20, 10)
        self.assertEqual(await self.ways(SMALL), {WAY_DIFFERENCE: 0, WAY_RENEW: 100})
        self.assertIsNone((await self.view()).choice(CURRENT))

    async def test_a_larger_package_that_is_not_dearer_costs_nothing(self) -> None:
        await self.edit(ResellerPlan, BIG, price=80)
        self.assertEqual((await self.ways(BIG))[WAY_DIFFERENCE], 0)
        await self.change(charge=True, agreed=0)
        self.assertEqual((await self.wallet(), await self.total("rep")), (1000, Share(600, 300)))


class ChangeTests(OwnerCase):
    async def test_free_changes_only_the_capacity(self) -> None:
        self.assertIn("p3", await self.settle(PAY_FREE))
        sub = await self.sub()
        self.assertEqual((await self.wallet(), await self.total("rep"), await self.plan_of_shop()), (1000, Share(600, 300), BIG))
        self.assertEqual((sub.expires_at, sub.period_price, sub.period_paid), (self.ends, 400, 100))
        self.notice.assert_awaited_once()

    async def test_the_wallet_pays_once_and_never_more_than_was_shown(self) -> None:
        with self.assertRaisesRegex(ValueError, PRICE_CHANGED[:20]):
            await self.settle(PAY_WALLET, amount=299)
        await self.untouched()
        await self.settle(PAY_WALLET)
        with self.assertRaises(ValueError):
            await self.settle(PAY_WALLET)
        self.assertEqual(await self.wallet(), 700)

    async def test_a_poor_wallet_changes_nothing(self) -> None:
        await self.edit(BotUser, self.parent.shop_id, wallet_balance=299)
        with self.assertRaises(ValueError):
            await self.settle(PAY_WALLET)
        self.assertEqual((await self.wallet(), await self.total("rep"), await self.plan_of_shop()), (299, Share(200, 100), CURRENT))

    async def test_a_smaller_package_applies_now_without_money_back(self) -> None:
        await self.set_share(20, 10)
        await self.change(SMALL)
        sub = await self.sub()
        self.assertEqual((await self.wallet(), await self.total("rep"), sub.expires_at), (1000, Share(100, 50), self.ends))
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (80, 20))

    async def test_what_the_family_holds_must_fit_a_smaller_package(self) -> None:
        self.assertIn("سقف", (await self.view()).choice(SMALL).blocked)
        await self.set_share(90, 10)
        self.assertEqual(await self.ways(SMALL), {WAY_RENEW: 100}, "the 20 GB used now count only inside the period")
        for way in (WAY_DIFFERENCE, WAY_RENEW):
            with self.subTest(way=way), self.assertRaisesRegex(ValueError, "گیگ"):
                # 20 GB used and 90 GB passed on; a renewal empties the 20 but the sold part stays.
                self.panel.admins["rep"]["used_traffic"] = 120 * GB if way == WAY_RENEW else 20 * GB
                await self.edit(ResellerPlan, SMALL, included_gb=80 if way == WAY_RENEW else 100)
                await self.change(SMALL, way)
        await self.untouched()

    async def test_renewing_adds_the_new_length_and_a_fresh_start_drops_the_rest(self) -> None:
        result = await self.change(way=WAY_RENEW, charge=True, agreed=400)
        self.assertEqual((result["amount"], await self.wallet(), (result["expires_at"] - self.ends).days), (400, 600, 30))

    async def test_a_free_fresh_start_counts_only_the_old_payment(self) -> None:
        self.panel.admins["rep"]["used_traffic"] = 0
        await self.change(way=WAY_FRESH)
        sub = await self.sub()
        self.assertEqual((await self.wallet(), sub.period_paid, self.panel.admins["rep"]["used_traffic"]), (1000, 66, 0))
        self.assertGreater(sub.expires_at, self.ends)

    async def test_an_old_page_a_refusing_panel_and_a_bad_way_change_nothing(self) -> None:
        with self.assertRaisesRegex(ValueError, STALE_PAGE[:20]):
            await self.change(generation=4)
        with self.assertRaisesRegex(ValueError, WAY_CLOSED[:20]):
            await self.change(way="other")
        with self.assertRaisesRegex(ValueError, WAY_CLOSED[:20]):
            await self.change(CURRENT)
        self.panel.refuse["rep"] = PasarGuardError("no", 422)
        with self.assertRaises(ValueError):
            await self.change(charge=True)
        await self.untouched()

    async def test_a_sub_representative_and_a_payg_shop_have_no_package_here(self) -> None:
        async with self.Session() as session:
            child = await session.get(ResellerProfile, self.child.profile_id)
            with self.assertRaises(ValueError):
                await owner_change_view(session, child)
            self.assertIsNone(await package_door(session, child, OWNER))
        await self.edit(ResellerProfile, self.parent.profile_id, billing_mode="payg")
        with self.assertRaises(ValueError):
            await self.view()


class RightsTests(OwnerCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel.roles[7] = {**self.panel.roles[5], "id": 7, "name": "other"}
        await self.edit(ResellerPlan, BIG, pg_role_id=7, web_permissions="payments,plans", bot_permissions="payments,plans")

    async def test_the_new_role_and_permissions_come_with_the_package(self) -> None:
        self.without_children()
        self.assertTrue((await self.view()).choice(BIG).changes_rights)
        await self.change()
        profile = await self.profile()
        self.assertEqual(set(profile.web_permissions.split(",")), {"payments", "plans", "dashboard", "shop_settings"})
        self.assertEqual((profile.bot_permissions, profile.can_approve_receipts, profile.pg_role_id), (profile.web_permissions, True, 7))
        self.assertIn(("rep", {"role_id": 7}), self.panel.writes)

    async def test_the_same_rights_leave_the_owners_own_settings(self) -> None:
        await self.edit(ResellerPlan, BIG, pg_role_id=None, web_permissions=None, bot_permissions=None)
        await self.edit(ResellerProfile, self.parent.profile_id, web_permissions="orders", pg_role_id=9)
        await self.change()
        profile = await self.profile()
        self.assertEqual((profile.web_permissions, profile.pg_role_id), ("orders", 9))

    async def test_another_role_narrows_the_sub_representatives_too(self) -> None:
        self.panel.roles[7]["access"] = {"allowed_group_ids": [1]}
        self.assertIsNone((await self.view()).choice(BIG).blocked)
        with patch("app.services.representative_role_follow._remember", AsyncMock()):
            await self.change()
        self.assertEqual(self.panel.admins["rep"]["role"]["id"], 7)
        self.assertEqual(self.panel.allowed("sub"), [1])

    async def test_an_owner_role_is_never_given(self) -> None:
        self.without_children()
        self.panel.roles[7]["is_owner"] = True
        with self.assertRaises(ValueError):
            await self.change(charge=True)
        await self.untouched()

    async def test_a_role_the_panel_did_not_take_is_reported_and_kept_for_the_next_save(self) -> None:
        self.without_children()
        write = self.panel.modify_admin

        async def refuse_role(username: str, payload: dict) -> dict:
            if "role_id" in payload:
                raise PasarGuardError("no", 500)
            return await write(username, payload)

        with patch.object(self.panel, "modify_admin", refuse_role):
            result = await self.change()
        self.assertIn(ROLE_NOT_SET, result["warnings"])
        self.assertEqual(((await self.profile()).pg_role_id, await self.plan_of_shop()), (7, BIG))

    async def test_the_representative_alone_still_cannot_take_it(self) -> None:
        with self.assertRaisesRegex(ValueError, NEEDS_SUPPORT[:20]):
            await self.move(BIG)
        with self.assertRaisesRegex(ValueError, NEEDS_SUPPORT[:20]):
            async with self.Session() as session:
                await create_package_order(
                    session, owner=await session.get(BotUser, self.parent.shop_id),
                    profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=BIG, generation=0,
                )


class InvoiceTests(OwnerCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.edit(BotUser, self.parent.shop_id, telegram_id=555)

    async def orders(self) -> list[Order]:
        async with self.Session() as session:
            return list(await session.scalars(select(Order).order_by(Order.id)))

    async def pay(self, order_id: int) -> Order:
        async with self.Session() as session:
            order = await session.get(Order, order_id)
            order.status, order.payment_method = "paid", "card"
            session.add(Payment(order_id=order_id, user_id=order.user_id, amount=order.amount, method="card", status="approved"))
            await session.commit()
            with patch("app.services.stuck_order_resolution.notify_payer", AsyncMock()):
                return await fulfill_paid_order(session, order)

    def test_the_note_says_what_was_chosen(self) -> None:
        for difference in (True, False):
            note = format_note(3, 7, difference=difference, by_owner=True)
            self.assertEqual((parse_note(note), pays_difference(note), chosen_by_owner(note)), ((3, 7), difference, True))
        self.assertFalse(chosen_by_owner(format_note(3, 7, difference=True)))
        self.assertIsNone(parse_note("res_pkg:3:7:o:d"))

    async def test_nothing_changes_until_it_is_paid_and_sending_twice_makes_one(self) -> None:
        await self.settle(PAY_INVOICE)
        await self.settle(PAY_INVOICE)
        [order] = await self.orders()
        self.assertEqual((order.amount, order.status, order.reseller_id, order.user_id), (300, "pending", None, self.parent.shop_id))
        button = self.notice.await_args.kwargs["markup"].inline_keyboard[0][0]
        self.assertEqual((button.callback_data, self.notice.await_args.kwargs["from_platform"]), (f"pay:back:{order.id}", True))
        await self.untouched()
        paid = await self.pay(int(order.id))
        sub = await self.sub()
        self.assertEqual((paid.status, await self.wallet(), await self.total("rep")), ("delivered", 1000, Share(600, 300)))
        self.assertEqual((sub.expires_at, sub.period_paid), (self.ends, 400))

    async def test_a_paid_invoice_brings_the_new_rights(self) -> None:
        self.without_children()
        self.panel.roles[7] = {**self.panel.roles[5], "id": 7, "name": "other"}
        await self.edit(ResellerPlan, BIG, pg_role_id=7, web_permissions="plans")
        await self.settle(PAY_INVOICE, way=WAY_RENEW, amount=400)
        await self.pay(int((await self.orders())[0].id))
        profile = await self.profile()
        self.assertEqual((profile.plan_id, profile.pg_role_id, "plans" in profile.web_permissions), (BIG, 7, True))

    async def test_an_invoice_applied_before_a_stop_is_closed_and_the_owner_is_told(self) -> None:
        for way, amount in ((WAY_DIFFERENCE, 300), (WAY_RENEW, 400)):
            await self.settle(PAY_INVOICE, way=way, amount=amount)
        order_id = int((await self.orders())[0].id)
        with patch("app.services.pg_admin_subscription._panel_step", AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await self.pay(order_id)
        async with self.Session() as session:
            order = await session.get(Order, order_id)
            self.assertEqual(order.status, "delivering")
            order.status = "paid"
            await session.commit()
            with patch("app.services.owner_package_notice.warn_owner_about_package", AsyncMock()) as told:
                self.assertEqual((await fulfill_paid_order(session, order)).status, "delivered")
        self.assertEqual(told.await_args.kwargs["warnings"], [STOPPED_MIDWAY])
        sub = await self.sub()
        self.assertEqual((await self.wallet(), (await self.profile()).plan_id), (1000, BIG))
        self.assertNotEqual(sub.limits_version, sub.limits_applied_version, "the scheduler writes the paid limits")

    async def test_an_overtaken_invoice_returns_the_money_to_the_wallet(self) -> None:
        await self.settle(PAY_INVOICE)
        async with self.Session() as session:
            await renew_package(
                session, owner=await session.get(BotUser, self.parent.shop_id),
                profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=CURRENT, generation=0,
            )
        with self.assertRaises(ValueError):
            await self.pay(int((await self.orders())[0].id))
        self.assertEqual((await self.wallet(), await self.plan_of_shop()), (1000 - 100 + 300, CURRENT))

    async def test_what_cannot_be_invoiced(self) -> None:
        with self.assertRaisesRegex(ValueError, NO_INVOICE_FOR_FRESH[:20]):
            await self.settle(PAY_INVOICE, way=WAY_FRESH, amount=334)
        with self.assertRaises(ValueError):
            await self.settle(PAY_INVOICE, plan_id=SMALL, amount=0)
        with self.assertRaisesRegex(ValueError, PRICE_CHANGED[:20]):
            await self.settle(PAY_INVOICE, amount=1)
        await self.edit(BotUser, self.parent.shop_id, telegram_id=-5)
        with self.assertRaisesRegex(ValueError, NO_TELEGRAM[:20]):
            await self.settle(PAY_INVOICE)
        self.assertEqual(await self.orders(), [])

    async def test_an_undelivered_message_is_said(self) -> None:
        self.notice.return_value = False
        self.assertIn("نرسید", await self.settle(PAY_INVOICE))


class PageTests(OwnerCase):
    async def call(self, method: str, staff: dict, form: dict | None = None):
        app = FastAPI()
        self.render = unittest.mock.Mock(return_value="page")
        register_owner_package_pages(app, render=self.render, require_admin=lambda: {}, get_db=lambda: None)
        route = next(one.endpoint for one in app.routes if method in getattr(one, "methods", ()) and one.path.endswith("/package"))
        request = SimpleNamespace(form=AsyncMock(return_value=form or {}), query_params={})
        async with self.Session() as session:
            return await route(self.parent.shop_id, request, staff=staff, session=session)

    def form(self, **changes: str) -> dict[str, str]:
        return {"plan_id": str(BIG), "generation": "0", "way": WAY_DIFFERENCE, "payment": PAY_WALLET, "amount_difference": "300", **changes}

    async def test_only_the_owner_sees_and_uses_it(self) -> None:
        for staff in OTHERS:
            for method in ("GET", "POST"):
                with self.subTest(staff=staff, method=method):
                    self.assertIn("err=", (await self.call(method, staff, self.form())).headers["location"])
            async with self.Session() as session:
                self.assertIsNone(await package_door(session, await session.get(ResellerProfile, self.parent.profile_id), staff))
        await self.untouched()
        with self.assertRaisesRegex(ValueError, OWNER_ONLY):
            from app.services.owner_package_change import assert_owner
            assert_owner({"role": "admin"})

    async def test_the_owner_opens_the_page_and_saves(self) -> None:
        self.assertEqual(await self.call("GET", OWNER), "page")
        self.assertEqual(self.render.call_args.args[2]["wallet"], 1000)
        answer = await self.call("POST", OWNER, self.form())
        self.assertIn("ok=", answer.headers["location"])
        self.assertEqual(await self.wallet(), 700)

    async def test_a_made_up_form_is_refused(self) -> None:
        from urllib.parse import quote

        for broken in ({"way": "x"}, {"amount_difference": "-1"}, {"plan_id": "99999999999"}, {"generation": ""}, {"amount_difference": "nan"}):
            with self.subTest(broken=broken):
                self.assertIn(quote(BAD_FORM), (await self.call("POST", OWNER, self.form(**broken))).headers["location"])
        self.assertIn("err=", (await self.call("POST", OWNER, self.form(payment="gift"))).headers["location"])
        await self.untouched()


class BotTests(OwnerCase):
    async def press(self, data: str, *, is_owner: bool = True) -> SimpleNamespace:
        callback = SimpleNamespace(data=data, answer=AsyncMock(), message=object(), from_user=None)
        handler = bot.apply_change if data.startswith("rpc:g:") else bot.open_screen
        with (
            patch("app.bot.auth.is_bot_owner_principal", AsyncMock(return_value=is_owner)),
            patch("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)),
            patch.object(bot, "is_platform_admin", return_value=is_owner),
            patch.object(bot, "safe_edit_text", AsyncMock()) as shown,
        ):
            async with self.Session() as session:
                await handler(callback, session=session, db_user=BotUser(id=1, telegram_id=1, role="admin"))
        self.alert = next((call.args[0] for call in callback.answer.await_args_list if call.args), None)
        return shown

    @staticmethod
    def buttons(shown) -> list[str]:
        return [button.callback_data for row in shown.await_args.kwargs["reply_markup"].inline_keyboard for button in row]

    async def test_the_owner_walks_through_every_screen(self) -> None:
        shop, data = self.parent.shop_id, f"rpc:l:{self.parent.shop_id}"
        for wanted in (f"rpc:p:{shop}:{BIG}", f"rpc:w:{shop}:{BIG}:d", f"rpc:a:{shop}:{BIG}:0:d:w:300", f"rpc:g:{shop}:{BIG}:0:d:w:300"):
            shown = await self.press(data)
            self.assertIn(wanted, self.buttons(shown))
            self.assertTrue(all(len(one.encode()) <= 64 for one in self.buttons(shown)))
            data = wanted
        await self.press(data)
        self.assertEqual((await self.wallet(), await self.plan_of_shop()), (700, BIG))
        await self.press(data)
        self.assertEqual(await self.wallet(), 700)
        self.assertTrue(self.alert)

    async def test_nobody_else_can(self) -> None:
        for data in (f"rpc:l:{self.parent.shop_id}", f"rpc:g:{self.parent.shop_id}:{BIG}:0:d:z:300"):
            shown = await self.press(data, is_owner=False)
            shown.assert_not_awaited()
        await self.untouched()

    async def test_a_forged_price_is_refused(self) -> None:
        await self.press(f"rpc:g:{self.parent.shop_id}:{BIG}:0:d:w:1")
        await self.untouched()
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(Order)), 0)


if __name__ == "__main__":
    unittest.main()
