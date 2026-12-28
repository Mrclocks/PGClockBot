"""A PAYG representative pays for its sub-representative's volume when it gives it: once, in full, for good."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select

from app.api.sub_representative_pages import register_sub_representative_pages
from app.bot import form_wizard
from app.bot.handlers import reseller_reps, sub_representative_volume_bot
from app.db.models import (
    BotUser,
    OrgPrincipal,
    PgAdminSubscription,
    ResellerBillingTransaction,
    ResellerCharge,
    ResellerPlan,
    ResellerProfile,
    ShopCreditAccount,
    UserService,
)
from app.services import representative_desk as desk
from app.services.billing import GB, tick_reseller_usage
from app.services.org_principals import attach_org_principal_fields, ensure_owner_principal
from app.services.child_packages import PackageValues, save_package
from app.services.payg_gate import quote_shop_change
from app.services.payg_pricing import ChargeEvent, ServiceChange
from app.services.payg_reconcile import sweep_stale_pending
from app.services.principal_child_provisioning import ChildProvisionError, Level2ProvisionRequest, provision_level2_child
from app.services.principal_l2_lifecycle import PrincipalLifecycleError
from app.services.representative_creation import finish_pending_children
from app.services.representative_rights import staff_may_create_children
from app.services.representative_shares import ShareError, total_of
from tests.representative_family import Member, add_member
from tests.test_representative_creation import REFUSED, TIMEOUT, CreationCase

RATE = 1_000
START = 100_000


class PrepaidCase(CreationCase):
    """``rep`` pays 1,000 toman per gigabyte and has 100,000 in its wallet; ``other`` has a fixed package."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        patcher = patch("app.services.representative_desk.get_pg", return_value=self.panel)
        patcher.start()
        self.addCleanup(patcher.stop)
        async with self.Session() as session:
            plan = ResellerPlan(name="payg", billing_mode="payg", price_per_gb=RATE, payg_basis="traffic")
            session.add(plan)
            await session.flush()
            self.plan_id = int(plan.id)
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            profile.billing_mode, profile.plan_id, profile.payg_wallet_linked = "payg", plan.id, True
            (await session.get(BotUser, self.parent.shop_id)).wallet_balance = START
            sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep"))
            sub.base_gb = sub.base_users = 0
            await session.commit()
        self.panel.add("rep")

    async def owner(self) -> dict:
        async with self.Session() as session:
            principal = await ensure_owner_principal(session)
            return attach_org_principal_fields({"role": "admin", "web_owner": True, "username": "owner"}, principal)

    async def plan(self, **values: object) -> None:
        async with self.Session() as session:
            plan = await session.get(ResellerPlan, self.plan_id)
            for name, value in values.items():
                setattr(plan, name, value)
            await session.commit()

    async def make(self, gb: int = 50, *, paid: int | None = None, key: str = "k1", name: str = "sub_one"):
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            return await provision_level2_child(session, staff, Level2ProvisionRequest(
                pg_username=name, idempotency_key=key, gb=gb, users=0, expected_amount=gb * RATE if paid is None else paid,
            ))

    async def give(self, principal_id: int, gb: int, paid: int | None, *, users: int = 0, staff: dict | None = None):
        staff = staff or await self.staff(self.parent)
        async with self.Session() as session:
            return await desk.change_share(session, staff, principal_id, gb=gb, users=users, expected_amount=paid)

    async def balance(self) -> int:
        async with self.Session() as session:
            return int((await session.get(BotUser, self.parent.shop_id)).wallet_balance)

    async def charges(self) -> list[tuple[str, int]]:
        async with self.Session() as session:
            rows = await session.execute(select(ResellerCharge.status, ResellerCharge.amount).order_by(ResellerCharge.id))
            return [(str(status), int(amount)) for status, amount in rows]

    async def share_of(self, name: str) -> int:
        async with self.Session() as session:
            return total_of(await session.scalar(
                select(PgAdminSubscription).where(PgAdminSubscription.pg_username == name)
            )).gb

    async def earlier_child(self, *, billing_mode: str = "fixed", gb: int | None = 30, used_gb: int = 5) -> Member:
        """A sub-representative made before shares existed."""
        async with self.Session() as session:
            child = await add_member(
                session, "old", parent_id=self.parent.principal_id, gb=gb, billing_mode=billing_mode, in_family=False
            )
            await session.commit()
        self.panel.add("old", gb=gb or 0, used_gb=used_gb)
        return child


class CreationTests(PrepaidCase):
    async def test_the_price_leaves_the_wallet_with_the_volume(self) -> None:
        result = await self.make(50)
        self.assertFalse(result.pending)
        self.assertEqual((self.panel.gb("sub_one"), await self.share_of("sub_one")), (50, 50))
        self.assertIsNone(self.panel.admins["rep"]["data_limit"], "a PAYG representative itself stays unlimited")
        self.assertEqual((await self.balance(), await self.charges()), (50_000, [("settled", 50_000)]))

    async def test_a_repeated_form_pays_once(self) -> None:
        results = await asyncio.gather(*(self.make(30) for _ in range(3)), return_exceptions=True)
        self.assertEqual([r for r in results if isinstance(r, Exception)], [])
        self.assertEqual((await self.children(), await self.balance()), (1, 70_000))

    async def test_without_enough_credit_nothing_happens(self) -> None:
        with self.assertRaises(ChildProvisionError) as caught:
            await self.make(101)
        self.assertEqual(caught.exception.code, "not_paid")
        self.assertEqual((await self.children(), await self.balance(), await self.charges()), (0, START, []))
        self.assertNotIn("sub_one", self.panel.admins)

    async def test_a_price_that_was_not_shown_is_not_taken(self) -> None:
        for paid in (0, 49_999, 50_001):
            with self.subTest(paid=paid), self.assertRaises(ChildProvisionError):
                await self.make(50, paid=paid)
        self.assertEqual((await self.children(), await self.balance()), (0, START))

    async def test_a_definite_refusal_returns_the_money_and_a_new_try_pays_again(self) -> None:
        self.panel.refuse["sub_one"] = REFUSED
        with self.assertRaises(ChildProvisionError):
            await self.make(50)
        self.assertEqual((await self.children(), await self.balance()), (0, START))
        self.panel.refuse.clear()
        await self.make(50)
        self.assertEqual((await self.balance(), await self.charges()), (50_000, [("refunded", 50_000), ("settled", 50_000)]))

    async def test_a_lost_answer_keeps_the_money_until_the_outcome_is_known(self) -> None:
        with patch.object(self.panel, "create_admin", AsyncMock(side_effect=TIMEOUT)):
            self.assertTrue((await self.make(50)).pending)
        self.assertEqual((await self.balance(), await self.charges()), (50_000, [("pending", 50_000)]))
        async with self.Session() as session:
            late = datetime.now(timezone.utc) + timedelta(days=1)
            self.assertEqual(await sweep_stale_pending(session, now=late), 0, "its creation closes it, not the review list")
        await self.age_pending()
        self.assertEqual(await finish_pending_children(self.Session, self.panel), 1)
        self.assertEqual((await self.balance(), await self.charges()), (50_000, [("settled", 50_000)]))

    async def test_a_late_refusal_returns_the_money_once(self) -> None:
        with patch.object(self.panel, "create_admin", AsyncMock(side_effect=TIMEOUT)):
            await self.make(50)
        await self.age_pending()
        self.panel.refuse["sub_one"] = REFUSED
        for _ in range(2):
            await finish_pending_children(self.Session, self.panel)
        self.assertEqual((await self.balance(), await self.charges()), (START, [("refunded", 50_000)]))

    async def test_a_fixed_package_is_split_and_not_charged(self) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.other.profile_id)
            profile.can_create_children = True
            await session.commit()
        await self.create("fixed_kid", gb=20, users=0, member=self.other)
        self.assertEqual((self.panel.gb("other"), await self.charges()), (180, []))


class MoreVolumeTests(PrepaidCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.pid = (await self.make(50)).principal.id

    async def test_only_the_added_volume_is_paid(self) -> None:
        await self.give(self.pid, 70, 20_000)
        self.assertEqual((self.panel.gb("sub_one"), await self.balance()), (70, 30_000))
        await self.give(self.pid, 70, 0, users=5)
        self.assertEqual((self.panel.users("sub_one"), await self.balance()), (5, 30_000))

    async def test_two_taps_at_once_pay_once(self) -> None:
        results = await asyncio.gather(*(self.give(self.pid, 70, 20_000) for _ in range(3)), return_exceptions=True)
        self.assertGreaterEqual(sum(not isinstance(r, Exception) for r in results), 1)
        self.assertEqual((await self.share_of("sub_one"), await self.balance()), (70, 30_000))

    async def test_paid_volume_is_never_lowered_or_taken_back(self) -> None:
        for staff in (await self.staff(self.parent), await self.owner()):
            with self.assertRaises(ShareError):
                await self.give(self.pid, 49, 0, staff=staff)
            async with self.Session() as session:
                with self.assertRaises(ShareError):
                    await desk.take_back(session, staff, self.pid)
        async with self.Session() as session:
            card = await desk.child_card(session, await desk.managed_family(session, staff, self.pid))
        self.assertEqual((card.unsold_gb, self.panel.gb("sub_one"), await self.balance()), (0, 50, 50_000))

    async def test_a_silent_panel_delays_the_volume_and_keeps_the_payment(self) -> None:
        self.panel.refuse["sub_one"] = TIMEOUT
        self.assertFalse((await self.give(self.pid, 60, 10_000)).applied)
        self.assertEqual((await self.share_of("sub_one"), await self.balance()), (60, 40_000))
        self.panel.refuse.clear()
        await self.give(self.pid, 60, 0)
        self.assertEqual((self.panel.gb("sub_one"), await self.balance()), (60, 40_000))

    async def test_without_credit_or_with_an_overdue_debt_nothing_changes(self) -> None:
        with self.assertRaises(ShareError):
            await self.give(self.pid, 101, 51_000)
        async with self.Session() as session:
            session.add(ShopCreditAccount(shop_id=self.parent.shop_id, credit_limit=0, restriction=2))
            await session.commit()
        with self.assertRaises(ShareError):
            await self.give(self.pid, 60, 10_000)
        self.assertEqual((self.panel.gb("sub_one"), await self.balance()), (50, 50_000))

    async def test_sales_of_the_child_and_the_parents_usage_do_not_pay_for_it_again(self) -> None:
        async with self.Session() as session:
            child = await session.get(ResellerProfile, (await session.get(OrgPrincipal, self.pid)).reseller_profile_id)
            sale = ServiceChange(ChargeEvent.CREATE, data_limit_bytes=10 * GB, days=30)
            self.assertIsNone(await quote_shop_change(session, child.user_id, sale))
            self.assertIsNone(await tick_reseller_usage(session, child, {"used_traffic": 10 * GB}))
        self.assertEqual(await self.balance(), 50_000)

    async def test_another_representative_reaches_neither_the_child_nor_the_wallet(self) -> None:
        with self.assertRaises(PrincipalLifecycleError):
            await self.give(self.pid, 60, 10_000, staff=await self.staff(self.other))
        self.assertEqual((self.panel.gb("sub_one"), await self.balance()), (50, 50_000))

    async def test_the_owner_giving_volume_charges_the_representative_above(self) -> None:
        await self.give(self.pid, 60, 10_000, staff=await self.owner())
        self.assertEqual((self.panel.gb("sub_one"), await self.balance()), (60, 40_000))


class WhoMayTests(PrepaidCase):
    async def test_only_a_price_per_gigabyte_alone_allows_sub_representatives(self) -> None:
        for values, allowed in (
            ({"payg_basis": "traffic", "payg_charge_upfront": False}, True),
            ({"payg_basis": "traffic", "payg_charge_upfront": True}, True),
            ({"payg_basis": "user", "payg_user_price": 5_000}, False),
            ({"payg_basis": "user_traffic", "payg_user_price": 5_000}, False),
            ({"payg_basis": "traffic", "price_per_gb": 0, "payg_charge_upfront": True}, False),
        ):
            with self.subTest(values=values):
                await self.plan(**values)
                self.assertEqual(staff_may_create_children(await self.staff(self.parent)), allowed)

    async def test_without_a_price_only_the_owner_adds_volume(self) -> None:
        pid = (await self.make(50)).principal.id
        await self.plan(payg_basis="user", payg_user_price=5_000)
        with self.assertRaises(ShareError):
            await self.give(pid, 60, None)
        await self.give(pid, 50, None, users=7)
        await self.give(pid, 60, None, staff=await self.owner())
        self.assertEqual((self.panel.gb("sub_one"), await self.balance()), (60, 50_000))


class EarlierChildTests(PrepaidCase):
    async def offer(self, child: Member) -> int:
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            offer = await desk.offer_for(session, staff, await desk.managed_family(session, staff, child.principal_id))
        return offer.paid_gb

    async def test_volume_it_already_has_is_kept_and_not_paid_again(self) -> None:
        child = await self.earlier_child(gb=30)
        self.assertEqual((await self.offer(child), self.panel.gb("old")), (30, 30))
        await self.give(child.principal_id, 40, 10_000)
        self.assertEqual((self.panel.gb("old"), await self.balance()), (40, 90_000))

    async def test_a_renewal_costs_exactly_what_its_window_showed(self) -> None:
        child = await self.earlier_child(gb=30)
        await self.give(child.principal_id, 30, 0)
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            package = await save_package(session, staff, PackageValues(name="ten", gb=10, duration_days=30))
            family = await desk.managed_family(session, staff, child.principal_id)
            card = await desk.child_card(session, family)
            shown = desk.renewal_price(await desk.offer_for(session, staff, family), card, package)
        for wrong in (None, shown - RATE):
            with self.assertRaises(ShareError):
                await self.renew(child, package.id, wrong)
        await self.renew(child, package.id, shown)
        self.assertEqual((self.panel.gb("old"), START - await self.balance()), (40, shown))

    async def renew(self, child: Member, package_id: int, paid: int | None) -> None:
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            await desk.renew(session, staff, child.principal_id, package_id=package_id, generation=0, expected_amount=paid)

    async def test_giving_volume_is_not_a_way_to_get_it_free(self) -> None:
        child = await self.earlier_child(billing_mode="payg", gb=None, used_gb=5)
        async with self.Session() as session:
            session.add(UserService(
                bot_user_id=child.shop_id, shop_id=child.shop_id, pg_username="big", quota_data_limit_bytes=80 * GB,
            ))
            await session.commit()
        self.assertEqual(await self.offer(child), 5, "sold but never paid volume still has its price")
        with self.assertRaises(ShareError):
            await self.give(child.principal_id, 80, 0)
        await self.give(child.principal_id, 80, 75_000)
        self.assertEqual(await self.balance(), 25_000)

    async def test_volume_paid_at_sale_is_not_paid_twice(self) -> None:
        child = await self.earlier_child(billing_mode="payg", gb=None, used_gb=5)
        async with self.Session() as session:
            session.add(ResellerCharge(
                shop_id=child.shop_id, event="create", status="settled", request_key="order:1", amount=20_000,
                bytes_charged=20 * GB, idempotency_key="payg:old:1", quantity=1,
            ))
            await session.commit()
        self.panel.add_customer(child.pg_username, 1, gb=20, used_gb=5)
        self.assertEqual(await self.offer(child), 20)


class ScreenTests(PrepaidCase):
    async def request(self, method: str, path: str, *, staff: dict | None = None, **data: object) -> httpx.Response:
        from app.api.app import render

        staff = staff or {**await self.staff(self.parent), "nav_perms": set()}

        async def get_db():
            async with self.Session() as session:
                yield session

        app = FastAPI()
        register_sub_representative_pages(app, render=render, require_staff=lambda: staff, get_db=get_db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, data=data or None)

    async def test_the_web_forms_carry_the_price_and_send_it_back(self) -> None:
        page = (await self.request("GET", "/resellers/children/new")).text
        self.assertIn(f'data-prepaid-rate="{RATE}"', page)
        self.assertIn(f'data-prepaid-balance="{START}"', page)
        made = await self.request(
            "POST", "/resellers/children", username="sub_web", gb=10, users=0, idempotency_key="web-1", expected_amount=10_000
        )
        self.assertEqual(made.status_code, 200)
        async with self.Session() as session:
            pid = await session.scalar(select(OrgPrincipal.id).where(OrgPrincipal.pg_username == "sub_web"))
        card = (await self.request("GET", f"/resellers/children/{pid}")).text
        self.assertIn('data-prepaid-paid="10"', card)
        self.assertNotIn("take-back", card)
        await self.request("POST", f"/resellers/children/{pid}/share", gb=15, users=0)
        self.assertEqual(await self.balance(), 90_000, "a form that showed no price buys nothing")
        await self.request("POST", f"/resellers/children/{pid}/share", gb=15, users=0, expected_amount=5_000)
        self.assertEqual((self.panel.gb("sub_web"), await self.balance()), (15, 85_000))

    async def run_wizard(self, wizard: form_wizard.Wizard, staff: dict, values: dict) -> tuple[str, str]:
        async with self.Session() as session:
            note = await wizard.load_summary(session, staff, values)
        async with self.Session() as session:
            return note, await wizard.submit(session, staff, values)

    async def test_both_bots_show_the_price_before_saving(self) -> None:
        pid = (await self.make(50)).principal.id
        cases = (
            (reseller_reps.SHARE_WIZARD, await self.staff(self.parent), 60),
            (sub_representative_volume_bot.OWNER_SHARE_WIZARD, await self.owner(), 70),
        )
        for wizard, staff, gb in cases:
            with self.subTest(wizard=wizard.key):
                values = {"principal_id": pid, "gb": gb, "users": 0}
                note, _saved = await self.run_wizard(wizard, staff, values)
                self.assertIn("10٬000", note)
                self.assertIn("برگشت ندارد", note)
                self.assertIn(note, form_wizard.summary_text(wizard, values, note))
        self.assertEqual((self.panel.gb("sub_one"), await self.balance()), (70, 30_000))

    async def test_the_shop_bot_creates_one_after_showing_the_price(self) -> None:
        values = {"username": "sub_bot", "gb": 20, "users": 0, form_wizard.REQUEST_KEY: "a" * 32}
        with patch("app.services.representative_login.platform_bot_username", return_value="main_bot"):
            note, _card = await self.run_wizard(reseller_reps.CREATE_WIZARD, await self.staff(self.parent), values)
        self.assertIn("20٬000", note)
        self.assertEqual((self.panel.gb("sub_bot"), await self.balance()), (20, 80_000))

    async def test_a_fixed_package_shows_no_price(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await reseller_reps.price_summary(session, await self.staff(self.other), {"gb": 5}), "")

    async def test_the_ledger_names_what_was_bought(self) -> None:
        await self.make(50)
        async with self.Session() as session:
            row = await session.scalar(select(ResellerBillingTransaction))
            self.assertEqual(int(await session.scalar(select(func.count()).select_from(ResellerBillingTransaction))), 1)
        self.assertEqual((row.amount, row.balance_after), (-50_000, 50_000))
        self.assertIn("sub_one", row.note)
