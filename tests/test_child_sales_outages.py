"""The whole sale of sub-representation while PasarGuard fails at every single call of it, one after the other.

Whatever the moment, nobody pays twice, a paid buyer ends with exactly one login or with the money back, and the family never
has more volume than the representative bought.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

from sqlalchemy import func, select, text

from app.db.models import OrgPrincipal, PgAdminSubscription
from app.jobs.representative_families import run_representative_families
from app.services import representative_desk as desk
from app.services.child_application_decisions import approve, reject
from app.services.org_principals import DEPTH_TWO
from app.services.pasarguard import PasarGuardError
from tests.child_sales_case import FUNDS, PRICE, SalesCase
from tests.fake_family_panel import FakeFamilyPanel

BOUGHT_GB, SOLD_GB = 200, 50
NAME = "ali_shop"
# More calls than any of the paths below makes; the sweep ends at the first one that is not reached.
CALLS_MAX = 60


class FailingPanel:
    """Answers like ``panel`` until call number ``fail_at``; that one and all after it fail until ``heal``.

    ``arrives``: the failing call was still carried out, only its answer is lost.
    """

    def __init__(self, panel: FakeFamilyPanel) -> None:
        self.panel, self.fail_at, self.arrives, self.count, self.has_failed = panel, 0, False, 0, False

    def break_at(self, call: int, *, arrives: bool) -> None:
        self.fail_at, self.arrives, self.count, self.has_failed = call, arrives, 0, False

    def heal(self) -> None:
        self.fail_at = 0

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.panel, name)
        if not asyncio.iscoroutinefunction(target):
            return target

        async def call(*args: Any, **kwargs: Any) -> Any:
            self.count += 1
            if not self.fail_at or self.count < self.fail_at:
                return await target(*args, **kwargs)
            if self.count == self.fail_at and self.arrives:
                await target(*args, **kwargs)
            self.has_failed = True
            if name == "get_admin_gate":
                return "unreachable", None
            raise PasarGuardError("timeout")

        return call


class OutageCase(SalesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.wire = FailingPanel(self.panel)
        modules = ("pasarguard", "representative_desk", "child_packages", "child_applications", "child_application_decisions")
        patches = [patch(f"app.services.{module}.get_pg", return_value=self.wire) for module in modules]
        patches += [patch("app.jobs.representative_families.get_pg", return_value=self.wire),
                    patch("app.jobs.representative_families.SessionLocal", self.Session),
                    patch("app.services.child_change_notices.notify_shop", self.told)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    async def attempt(self, decide, app_id: int) -> str:
        """Decide a request; the reason when it is refused, "" when it was accepted."""
        async with self.Session() as session:
            try:
                await decide(session, await self.staff(), app_id)
            except (ValueError, PasarGuardError) as exc:
                return str(exc) or "refused"
        return ""

    async def later(self) -> None:
        """The panel is back and the scheduled pass runs, more than once, an hour later."""
        self.wire.heal()
        async with self.Session() as session:
            for table in ("reseller_applications", "pg_admin_subscriptions"):
                await session.execute(text(f"UPDATE {table} SET updated_at = now() - interval '1 hour'"))
            await session.execute(text("UPDATE org_principal_provisions SET created_at = now() - interval '1 hour'"))
            await session.commit()
        for _ in range(2):
            await run_representative_families()

    async def children(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(OrgPrincipal).where(
                OrgPrincipal.depth == DEPTH_TWO, OrgPrincipal.status == "active"
            )) or 0)

    def check_volume(self) -> None:
        family = sum(self.panel.gb(name) for name in self.panel.admins if name != "other")
        self.assertLessEqual(family, BOUGHT_GB)
        self.assertGreater(self.panel.gb("rep"), 0, "no limit means unlimited volume")


class CreationOutageTests(OutageCase):
    async def sweep(self, *, arrives: bool, then_reject: bool = False) -> int:
        """One buyer per call of the approval; each is removed again so that the next one finds the same family."""
        for call in range(1, CALLS_MAX):
            buyer = await self.customer(9000 + call + CALLS_MAX * arrives)
            name = f"{NAME}_{call}_{int(arrives)}"
            app_id = await self.ask(buyer, username=name)
            await self.pay(app_id)
            self.wire.break_at(call, arrives=arrives)
            await self.attempt(approve, app_id)
            has_failed = self.wire.has_failed
            with self.subTest(call=call, arrives=arrives):
                if then_reject and await self.attempt(reject, app_id) == "":
                    await self.refunded(buyer, app_id, name)
                else:
                    await self.settled(buyer, app_id, name)
            await self.remove(buyer, name)
            if not has_failed:
                return call
        self.fail("the approval makes more calls than expected")

    async def settled(self, buyer: int, app_id: int, name: str) -> None:
        self.check_volume()
        await self.later()
        app = await self.app(app_id)
        self.assertIn(app.status, ("approved", "awaiting_approval"), app.last_error)
        if app.status == "awaiting_approval":
            self.assertNotIn(name, self.panel.admins, "a login nobody was told about")
            self.assertEqual(await self.attempt(approve, app_id), "")
        self.assertEqual((await self.app(app_id)).status, "approved")
        self.assertEqual(await self.funds(buyer), FUNDS - PRICE)
        self.assertEqual(self.panel.gb(name), SOLD_GB)
        self.assertEqual(await self.children(), 1)
        self.assertNotEqual(await self.attempt(reject, app_id), "", "a finished sale is not refunded")
        self.check_volume()

    async def refunded(self, buyer: int, app_id: int, name: str) -> None:
        """The money went back at once, so nothing may be there now or turn up later."""
        for _ in range(2):
            self.assertEqual((await self.app(app_id)).status, "rejected")
            self.assertEqual(await self.funds(buyer), FUNDS)
            self.assertNotIn(name, self.panel.admins)
            self.assertEqual(await self.children(), 0)
            await self.later()
        self.assertEqual(self.panel.gb("rep"), BOUGHT_GB)

    async def remove(self, buyer: int, name: str) -> None:
        self.wire.heal()
        async with self.Session() as session:
            child = await session.scalar(select(OrgPrincipal.id).where(OrgPrincipal.pg_username == name))
            if child is not None:
                with patch("app.services.resellers.assert_platform_may_delete_pg_admins"), patch.object(desk, "notify_reseller_revoked"):
                    await desk.remove_child(session, await self.staff(), int(child), reason="not needed any more", actor="test")

    async def test_a_call_that_never_arrives(self) -> None:
        self.assertGreater(await self.sweep(arrives=False), 3)

    async def test_a_call_whose_answer_is_lost(self) -> None:
        self.assertGreater(await self.sweep(arrives=True), 3)

    async def test_rejecting_right_after_an_outage_never_leaves_a_login_and_the_money(self) -> None:
        for arrives in (False, True):
            self.assertGreater(await self.sweep(arrives=arrives, then_reject=True), 3)


class RenewalOutageTests(OutageCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.automatic()
        # Enough for one renewal per call.
        self.rich = await self.customer(502, funds=CALLS_MAX * PRICE)
        await self.pay(await self.ask(self.rich, username=NAME))

    async def generation(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(PgAdminSubscription.renew_generation).where(PgAdminSubscription.pg_username == NAME)))

    async def sweep(self, *, arrives: bool) -> int:
        for call in range(1, CALLS_MAX):
            before, funds = await self.generation(), await self.funds(self.rich)
            app_id = await self.ask_renewal(self.rich)
            self.wire.break_at(call, arrives=arrives)
            try:
                await self.pay(app_id)
            except (ValueError, PasarGuardError):
                pass  # Refused before any money moved, or kept for a decision; both are checked below.
            has_failed = self.wire.has_failed
            with self.subTest(call=call, arrives=arrives):
                self.check_volume()
                await self.later()
                app = await self.app(app_id)
                if app.status == "awaiting_approval":
                    self.assertEqual(await self.attempt(approve, app_id), "")
                elif app.status == "pending_payment":
                    self.assertEqual(await self.funds(self.rich), funds)
                    await self.pay(app_id)
                self.assertEqual((await self.app(app_id)).status, "approved")
                self.assertEqual(await self.generation(), before + 1)
                self.assertEqual(await self.funds(self.rich), funds - PRICE)
                self.check_volume()
            if not has_failed:
                return call
        self.fail("the renewal makes more calls than expected")

    async def test_a_call_that_never_arrives(self) -> None:
        self.assertGreater(await self.sweep(arrives=False), 1)

    async def test_a_call_whose_answer_is_lost(self) -> None:
        self.assertGreater(await self.sweep(arrives=True), 1)


class ManyBuyersTests(OutageCase):
    async def test_everybody_at_once_never_gets_more_than_was_bought(self) -> None:
        """Eight buyers want fifty of two hundred each: they ask, pay and are approved all at the same moment."""
        buyers = [await self.customer(9500 + n) for n in range(8)]

        async def buy(buyer: int) -> bool:
            try:
                app_id = await self.ask(buyer)
                await self.pay(app_id)
            except ValueError:
                return False
            answers = await asyncio.gather(self.attempt(approve, app_id), self.attempt(approve, app_id))
            for _ in range(len(buyers)):
                if "" in answers or (await self.app(app_id)).status == "approved":
                    break
                answers = [await self.attempt(approve, app_id)]
            return True

        served = await asyncio.gather(*(buy(buyer) for buyer in buyers))
        await self.later()
        self.check_volume()
        self.assertEqual(await self.children(), sum(served))
        self.assertGreaterEqual(sum(served), 1)
        self.assertLess(sum(served) * SOLD_GB, BOUGHT_GB)
        for buyer, was_served in zip(buyers, served, strict=True):
            self.assertEqual(await self.funds(buyer), FUNDS - PRICE if was_served else FUNDS)
            self.assertEqual(await self.shop_of(buyer) is not None, was_served)
