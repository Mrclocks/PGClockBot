"""Staff turn one customer service off with a reason, keep its time, and only the right staff turn it back on."""

from __future__ import annotations

import importlib.util
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from aiogram.dispatcher.event.bases import SkipHandler
from fastapi import HTTPException
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.miniapp_pages import _owned_service_or_404, _with_admin_hold
from app.bot.handlers import service_hold_bot
from app.bot.handlers.service_hold_gate import held_target_service_id, refuse_held_service
from app.db.models import (
    AccountHold,
    AccountHoldItem,
    Base,
    BotUser,
    CustomerNotice,
    Order,
    OrderStatus,
    OrgPrincipal,
    ResellerProfile,
    ServiceFreeze,
    ServiceHold,
    UserService,
)
from app.services.account_hold_guard import assert_service_not_held, defer_reenable_to_holds, held_pg_user_ids
from app.services.customer_action_notices import notice_text
from app.services.org_principals import DEPTH_ONE, DEPTH_OWNER, DEPTH_TWO, STATUS_ACTIVE
from app.services.pasarguard import PasarGuardError
from app.services.service_cancellations import lock_service_mutation
from app.services import bot_feedback_texts as feedback
from app.services.service_cleanup import eligible_clauses
from app.services.service_hold_guard import SERVICE_HELD_REFUSAL, HoldMark, assert_service_not_admin_held
from app.services.service_hold_runner import process_unfinished_holds
from app.services.service_holds import count_held_services, list_held_services, release_service, staff_hold_rows, hold_service
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
DAY = 86400
SHOP_A, SHOP_B, CHILD = 81, 82, 83
CUSTOMER, OTHER = 101, 102
OWNER = {
    "role": "admin", "id": 1, "username": "root", "org_principal_id": 1,
    "org_depth": 0, "org_parent_id": None, "org_status": "active",
}
REASON = "استفادهٔ هم‌زمان بیش از حد مجاز"


def shop_staff(shop_id: int, perms: list[str] | None = None, principal_id: int | None = None) -> dict:
    staff = {
        "role": "reseller", "bot_user_id": shop_id, "id": shop_id, "username": f"shop{shop_id}",
        "permissions": ["services_disable"] if perms is None else perms,
    }
    if principal_id is not None:
        staff.update({"org_principal_id": principal_id, "org_depth": 1, "org_parent_id": 1, "org_status": "active",
                      "pg_permissions": ["admins.create"], "has_children": True})
    return staff


class FakePanel:
    """Panel users in memory with expiry; ``lose_next`` makes the next write land but lose its answer."""

    def __init__(self) -> None:
        self.users: dict[int, dict] = {}
        self.lose_next = False
        self.down = False
        self.modifies: list[tuple[int, dict]] = []

    def add(self, uid: int, *, status: str = "active", days: float | None = 10) -> None:
        expire = int(time.time() + days * DAY) if days is not None else None
        self.users[uid] = {"id": uid, "status": status, "expire": expire, "data_limit": 0, "used_traffic": 0}

    def _check(self, uid: int) -> None:
        if self.down:
            raise httpx.ConnectError("down")
        if uid not in self.users:
            raise PasarGuardError("gone", status_code=404)

    def _lost(self) -> None:
        if self.lose_next:
            self.lose_next = False
            raise httpx.ReadTimeout("answer lost after the write")

    async def get_user_by_id(self, uid: int) -> dict:
        self._check(uid)
        return dict(self.users[uid])

    async def set_disabled_by_id(self, uid: int, disabled: bool) -> dict:
        self._check(uid)
        self.users[uid]["status"] = "disabled" if disabled else "active"
        self._lost()
        return dict(self.users[uid])

    async def modify_user_by_id(self, uid: int, payload: dict) -> dict:
        self._check(uid)
        self.modifies.append((uid, dict(payload)))
        self.users[uid].update(payload)
        self._lost()
        return dict(self.users[uid])


class ServiceHoldHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.panel = FakePanel()
        self.patches = [
            patch("app.services.service_hold_runner.get_pg", return_value=self.panel),
            patch("app.services.service_hold_runner.get_pg_for_reseller", new=AsyncMock(return_value=self.panel)),
        ]
        for p in self.patches:
            p.start()
        await self._seed()

    async def asyncTearDown(self) -> None:
        for p in self.patches:
            p.stop()
        await self.engine.dispose()

    async def _seed(self) -> None:
        async with self.Session() as session:
            for shop in (SHOP_A, SHOP_B, CHILD):
                session.add(BotUser(id=shop, telegram_id=shop * 10, referral_code=f"s{shop}", role="reseller"))
            session.add_all([
                BotUser(id=CUSTOMER, telegram_id=1010, referral_code="c101", reseller_id=SHOP_A),
                BotUser(id=OTHER, telegram_id=1020, referral_code="c102", reseller_id=SHOP_B),
            ])
            await session.flush()
            for pid, shop in ((11, SHOP_A), (12, SHOP_B), (13, CHILD)):
                session.add(ResellerProfile(id=pid, user_id=shop, is_active=True, pg_admin_username=f"admin{shop}"))
            await session.flush()
            session.add(OrgPrincipal(id=1, depth=DEPTH_OWNER, status=STATUS_ACTIVE, pg_username="root"))
            await session.flush()
            session.add_all([
                OrgPrincipal(id=2, depth=DEPTH_ONE, parent_id=1, status=STATUS_ACTIVE, reseller_profile_id=11,
                             pg_username="pa"),
                OrgPrincipal(id=3, depth=DEPTH_ONE, parent_id=1, status=STATUS_ACTIVE, reseller_profile_id=12,
                             pg_username="pb"),
            ])
            await session.flush()
            session.add(OrgPrincipal(id=4, depth=DEPTH_TWO, parent_id=2, status=STATUS_ACTIVE,
                                     reseller_profile_id=13, pg_username="pc"))
            session.add_all([
                UserService(id=1, bot_user_id=CUSTOMER, shop_id=SHOP_A, pg_user_id=501, pg_username="a1"),
                UserService(id=2, bot_user_id=CUSTOMER, shop_id=SHOP_A, pg_user_id=502, pg_username="a2"),
                UserService(id=3, bot_user_id=OTHER, shop_id=SHOP_B, pg_user_id=503, pg_username="b1"),
                UserService(id=4, bot_user_id=CUSTOMER, shop_id=CHILD, pg_user_id=504, pg_username="c1"),
                UserService(id=5, bot_user_id=CUSTOMER, shop_id=SHOP_A, pg_user_id=505, pg_username="gone",
                            is_cancelled=True),
                UserService(id=6, bot_user_id=CUSTOMER, shop_id=None, pg_user_id=506, pg_username="p1"),
            ])
            await session.commit()
        for uid in (501, 502, 503, 504, 505, 506):
            self.panel.add(uid)

    async def hold(self, staff: dict, service_id: int = 1, reason: str = REASON) -> ServiceHold:
        async with self.Session() as session:
            return await hold_service(session, staff, service_id, reason)

    async def release(self, staff: dict, service_id: int = 1) -> ServiceHold:
        async with self.Session() as session:
            return await release_service(session, staff, service_id)

    async def job(self) -> None:
        async with self.Session() as session:
            await process_unfinished_holds(session)

    async def row(self, service_id: int = 1) -> ServiceHold:
        async with self.Session() as session:
            return await session.scalar(
                select(ServiceHold).where(ServiceHold.service_id == service_id).order_by(ServiceHold.id.desc())
            )

    async def notices(self) -> list[tuple[str, int | None, str]]:
        async with self.Session() as session:
            rows = await session.scalars(select(CustomerNotice).order_by(CustomerNotice.id))
            return [(n.action, n.service_id, n.reason) for n in rows]


class HoldAndReleaseTests(ServiceHoldHarness):
    async def test_hold_turns_only_that_service_off_and_release_restores_the_time_left(self) -> None:
        left = self.panel.users[501]["expire"] - int(time.time())
        row = await self.hold(OWNER)
        self.assertEqual(row.status, "held")
        self.assertEqual((self.panel.users[501]["status"], self.panel.users[502]["status"]), ("disabled", "active"))
        self.assertAlmostEqual(row.remaining_seconds, left, delta=5)
        # Time passes while held; the panel's own expiry would have eaten into it.
        async with self.Session() as session:
            await session.execute(sa.update(ServiceHold).values(created_at=datetime.now(timezone.utc) - timedelta(days=5)))
            await session.commit()
        done = await self.release(OWNER)
        self.assertEqual((done.status, self.panel.users[501]["status"]), ("released", "active"))
        self.assertAlmostEqual(self.panel.users[501]["expire"], int(time.time()) + left, delta=5)
        self.assertEqual([n[:2] for n in await self.notices()], [("service_hold", 1), ("service_hold_release", 1)])
        self.assertEqual((await self.notices())[0][2], REASON)

    async def test_a_reason_is_required(self) -> None:
        with self.assertRaises(ValueError):
            await self.hold(OWNER, reason="  ")
        self.assertIsNone(await self.row())
        self.assertEqual(self.panel.users[501]["status"], "active")

    async def test_holding_twice_is_refused(self) -> None:
        await self.hold(OWNER)
        with self.assertRaises(ValueError):
            await self.hold(OWNER)
        async with self.Session() as session:
            count = await session.scalar(select(sa.func.count(ServiceHold.id)))
        self.assertEqual(count, 1)

    async def test_releasing_twice_turns_on_once(self) -> None:
        await self.hold(OWNER)
        await self.release(OWNER)
        with self.assertRaises(ValueError):
            await self.release(OWNER)
        self.assertEqual(len(self.panel.modifies), 1)

    async def test_cancelled_service_cannot_be_held(self) -> None:
        with self.assertRaises(ValueError):
            await self.hold(OWNER, service_id=5)

    async def test_staff_change_made_on_the_panel_while_held_is_kept(self) -> None:
        row = await self.hold(OWNER)
        self.panel.users[501]["expire"] += 3 * DAY  # staff added three days directly on the panel
        await self.release(OWNER)
        self.assertAlmostEqual(self.panel.users[501]["expire"], int(time.time()) + row.remaining_seconds + 3 * DAY, delta=5)

    async def test_unlimited_service_comes_back_unlimited(self) -> None:
        self.panel.add(501, days=None)
        await self.hold(OWNER)
        await self.release(OWNER)
        self.assertEqual(self.panel.users[501], {**self.panel.users[501], "status": "active", "expire": None})
        self.assertEqual(self.panel.modifies, [(501, {"status": "active"})])

    async def test_on_hold_service_comes_back_on_hold_not_unlimited(self) -> None:
        self.panel.add(501, status="on_hold", days=None)
        await self.hold(OWNER)
        await self.release(OWNER)
        self.assertEqual(self.panel.users[501]["status"], "on_hold")
        self.assertEqual(self.panel.modifies, [(501, {"status": "on_hold"})])

    async def test_service_that_was_already_off_stays_off(self) -> None:
        self.panel.users[501]["status"] = "disabled"
        await self.hold(OWNER)
        await self.release(OWNER)
        self.assertEqual(self.panel.users[501]["status"], "disabled")

    async def test_a_path_that_wanted_it_on_while_held_gets_it_on_at_release(self) -> None:
        self.panel.users[501]["status"] = "disabled"
        await self.hold(OWNER)
        async with self.Session() as session:
            skipped = await defer_reenable_to_holds(session, [501])
            await session.commit()
        self.assertEqual(skipped, {501})
        await self.release(OWNER)
        self.assertEqual(self.panel.users[501]["status"], "active")


class UnknownOutcomeTests(ServiceHoldHarness):
    async def test_a_lost_disable_answer_is_retried_by_the_job(self) -> None:
        self.panel.lose_next = True
        row = await self.hold(OWNER)
        self.assertEqual(row.status, "disabling")
        await self.job()
        self.assertEqual((await self.row()).status, "held")
        self.assertEqual(self.panel.users[501]["status"], "disabled")

    async def test_panel_down_leaves_the_hold_for_the_job_and_still_blocks_the_service(self) -> None:
        self.panel.down = True
        row = await self.hold(OWNER)
        self.assertEqual(row.status, "applying")
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, SERVICE_HELD_REFUSAL[:20]):
                await assert_service_not_held(session, 1)
        self.panel.down = False
        await self.job()
        self.assertEqual(((await self.row()).status, self.panel.users[501]["status"]), ("held", "disabled"))

    async def test_a_lost_release_answer_writes_the_same_expiry_again(self) -> None:
        await self.hold(OWNER)
        self.panel.lose_next = True
        row = await self.release(OWNER)
        self.assertEqual(row.status, "enabling")
        await self.job()
        self.assertEqual((await self.row()).status, "released")
        first, second = self.panel.modifies
        self.assertEqual(first, second)

    async def test_release_waits_while_the_shop_is_suspended(self) -> None:
        await self.hold(OWNER)
        async with self.Session() as session:
            await session.execute(sa.update(ResellerProfile).where(ResellerProfile.user_id == SHOP_A)
                                  .values(billing_suspended_at=datetime.now(timezone.utc)))
            await session.commit()
        row = await self.release(OWNER)
        self.assertEqual((row.status, self.panel.users[501]["status"]), ("releasing", "disabled"))
        async with self.Session() as session:
            await session.execute(sa.update(ResellerProfile).values(billing_suspended_at=None))
            await session.commit()
        await self.job()
        self.assertEqual(((await self.row()).status, self.panel.users[501]["status"]), ("released", "active"))

    async def test_a_removed_panel_user_closes_the_hold_without_turning_anything_on(self) -> None:
        await self.hold(OWNER)
        del self.panel.users[501]
        await self.release(OWNER)
        self.assertEqual((await self.row()).status, "closed")


class ScopeTests(ServiceHoldHarness):
    async def test_shop_staff_hold_their_own_shops_services_only(self) -> None:
        await self.hold(shop_staff(SHOP_A))
        with self.assertRaises(PermissionError):
            await self.hold(shop_staff(SHOP_A), service_id=3)  # sold by another shop
        with self.assertRaises(PermissionError):
            await self.hold(shop_staff(SHOP_B), service_id=2)
        with self.assertRaises(PermissionError):
            await self.hold(shop_staff(SHOP_A), service_id=6)  # the platform's own service
        self.assertEqual(self.panel.users[503]["status"], "active")

    async def test_staff_without_the_permission_cannot_hold(self) -> None:
        with self.assertRaises(PermissionError):
            await self.hold(shop_staff(SHOP_A, perms=["customer_services"]))
        self.assertIsNone(await self.row())

    async def test_another_shop_cannot_release_and_cannot_see_the_hold(self) -> None:
        await self.hold(shop_staff(SHOP_A))
        with self.assertRaises(PermissionError):
            await self.release(shop_staff(SHOP_B))
        async with self.Session() as session:
            lines, _ = await list_held_services(session, shop_staff(SHOP_B))
            mine, _ = await list_held_services(session, shop_staff(SHOP_A))
            counts = [await count_held_services(session, staff) for staff in
                      (OWNER, shop_staff(SHOP_A), shop_staff(SHOP_B), shop_staff(SHOP_A, perms=["customer_services"]))]
        self.assertEqual((lines, [line.service_id for line in mine]), ([], [1]))
        self.assertEqual(counts, [1, 1, 0, 0], "the row of the users page counts exactly the list it opens")
        self.assertEqual(self.panel.users[501]["status"], "disabled")

    async def test_a_shop_cannot_lift_the_owners_hold(self) -> None:
        await self.hold(OWNER)
        with self.assertRaises(PermissionError):
            await self.release(shop_staff(SHOP_A))
        async with self.Session() as session:
            rows = await staff_hold_rows(session, shop_staff(SHOP_A), [1])
        self.assertFalse(rows[1].releasable)
        await self.release(OWNER)
        self.assertEqual(self.panel.users[501]["status"], "active")

    async def test_a_level_one_shop_reaches_its_level_two_shops_services(self) -> None:
        parent = shop_staff(SHOP_A, principal_id=2)
        await self.hold(shop_staff(CHILD), service_id=4)
        await self.release(parent, service_id=4)  # the shop above may lift its child's hold
        await self.hold(parent, service_id=4)
        with self.assertRaises(PermissionError):
            await self.release(shop_staff(CHILD), service_id=4)  # but not the other way round
        with self.assertRaises(PermissionError):
            await self.hold(shop_staff(SHOP_B, principal_id=3), service_id=4)


class GuardTests(ServiceHoldHarness):
    async def test_held_service_refuses_order_locks_and_customer_changes(self) -> None:
        await self.hold(OWNER)
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, SERVICE_HELD_REFUSAL[:20]):
                await lock_service_mutation(session, 1)
            await session.rollback()
            with self.assertRaisesRegex(ValueError, SERVICE_HELD_REFUSAL[:20]):
                await assert_service_not_admin_held(session, 1)
            self.assertEqual(await held_pg_user_ids(session, [501, 502]), {501})
            await lock_service_mutation(session, 2)  # the customer's other service is untouched

    async def test_hold_is_refused_while_an_order_is_being_applied(self) -> None:
        async with self.Session() as session:
            session.add(Order(user_id=CUSTOMER, amount=100, status=OrderStatus.DELIVERING.value, service_id=1,
                              reseller_id=SHOP_A))
            await session.commit()
        with self.assertRaises(ValueError):
            await self.hold(OWNER)
        self.assertEqual(self.panel.users[501]["status"], "active")

    async def test_a_frozen_service_hands_its_saved_time_to_the_hold(self) -> None:
        self.panel.users[501]["status"] = "disabled"
        expire = self.panel.users[501]["expire"]
        async with self.Session() as session:
            session.add(ServiceFreeze(service_id=1, shop_id=SHOP_A, user_id=CUSTOMER, status="frozen",
                                      remaining_seconds=4 * DAY, frozen_expire=expire,
                                      resume_by=datetime.now(timezone.utc) + timedelta(days=1)))
            await session.commit()
        row = await self.hold(OWNER)
        self.assertEqual((row.status, row.remaining_seconds), ("held", 4 * DAY))
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(ServiceFreeze.status)), "closed")
        await self.release(OWNER)
        self.assertEqual(self.panel.users[501]["status"], "active")
        self.assertAlmostEqual(self.panel.users[501]["expire"], int(time.time()) + 4 * DAY, delta=5)

    async def test_account_hold_release_leaves_the_held_service_off_until_its_own_release(self) -> None:
        await self.hold(OWNER)
        async with self.Session() as session:
            hold = AccountHold(kind="customer", target_user_id=CUSTOMER, scope_shop_id=0, status="held",
                               reason="x", actor="root")
            session.add(hold)
            await session.flush()
            session.add(AccountHoldItem(hold_id=hold.id, pg_user_id=501, service_id=1, state="skipped"))
            await session.commit()
            # The account hold is open: the service hold's release writes the time but leaves the user off.
        await self.release(OWNER)
        self.assertEqual(self.panel.users[501]["status"], "disabled")
        async with self.Session() as session:
            state = await session.scalar(select(AccountHoldItem.state))
        self.assertEqual(state, "disabled")  # the account hold's own release now turns it on

    async def test_notice_escapes_the_reason(self) -> None:
        text_out = notice_text("service_hold", service_name="<a1>", reason="<b>x</b>")
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text_out)
        self.assertNotIn("<b>x</b>", text_out)


class FakeCallback:
    """The parts of an aiogram callback the hold handlers use."""

    def __init__(self, data: str) -> None:
        self.data = data
        self.alerts: list[str] = []
        self.message = SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock())

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        if text:
            self.alerts.append(text)


class CustomerSurfaceTests(ServiceHoldHarness):
    def test_gate_picks_the_service_of_actions_and_leaves_the_card_open(self) -> None:
        self.assertEqual(held_target_service_id("svc:sub:7"), 7)
        self.assertEqual(held_target_service_id("svc:renew:7:2"), 7)
        self.assertEqual(held_target_service_id("guide:svc:9"), 9)
        self.assertEqual(held_target_service_id("loy:redeemsvc:3:9"), 9)
        self.assertIsNone(held_target_service_id("svc:view:7"))
        self.assertIsNone(held_target_service_id("svc:list:0"))
        self.assertIsNone(held_target_service_id("res:svc:1:7"))

    async def test_gate_refuses_only_the_customers_own_held_service(self) -> None:
        await self.hold(OWNER)
        async with self.Session() as session:
            own = FakeCallback("svc:sub:1")
            await refuse_held_service(own, session, SimpleNamespace(id=CUSTOMER))
            self.assertEqual(own.alerts, [SERVICE_HELD_REFUSAL])
            with self.assertRaises(SkipHandler):  # someone else's service: the real handler refuses it
                await refuse_held_service(FakeCallback("svc:sub:1"), session, SimpleNamespace(id=OTHER))
            with self.assertRaises(SkipHandler):  # not held
                await refuse_held_service(FakeCallback("svc:sub:2"), session, SimpleNamespace(id=CUSTOMER))

    async def test_mini_app_refuses_actions_on_a_held_service_but_opens_its_card(self) -> None:
        await self.hold(OWNER, service_id=6)
        user = SimpleNamespace(id=CUSTOMER)
        async with self.Session() as session:
            svc = await session.get(UserService, 6)
            with self.assertRaises(HTTPException) as caught:
                await _owned_service_or_404(session, svc, user)
            self.assertEqual(caught.exception.status_code, 409)
            self.assertIs(await _owned_service_or_404(session, svc, user, allow_held=True), svc)
            free = await session.get(UserService, 2)
            with self.assertRaises(HTTPException) as other_shop:
                await _owned_service_or_404(session, free, user)  # sold by shop A, not this Mini App
            self.assertEqual(other_shop.exception.status_code, 404)

    def test_mini_app_row_of_a_held_service_hides_the_link_and_every_action(self) -> None:
        row = _with_admin_hold({"subscription_url": "https://x/sub", "addons_allowed": True, "controls": {"a": 1}},
                               HoldMark("held", REASON))
        self.assertEqual((row["subscription_url"], row["addons_allowed"], row["controls"]), ("", False, {}))
        self.assertEqual(row["admin_hold"], {"reason": REASON})
        self.assertIsNone(_with_admin_hold({"subscription_url": "u"}, None)["admin_hold"])

    async def test_cleanup_never_picks_a_held_service(self) -> None:
        await self.hold(OWNER)
        async with self.Session() as session:
            ids = set(await session.scalars(select(UserService.id).where(*eligible_clauses())))
        self.assertNotIn(1, ids)
        self.assertIn(2, ids)


class BotScreenTests(ServiceHoldHarness):
    async def open_screen(self, staff: dict | None, data: str) -> FakeCallback:
        callback = FakeCallback(data)
        with patch.object(service_hold_bot, "hold_actor", new=AsyncMock(return_value=staff)):
            async with self.Session() as session:
                await service_hold_bot.shb_show(callback, session, SimpleNamespace(id=1))
        return callback

    async def test_other_shop_cannot_open_the_screen(self) -> None:
        callback = await self.open_screen(shop_staff(SHOP_B), "shb:1")
        self.assertEqual(callback.alerts, [feedback.NO_ACCESS])
        callback.message.edit_text.assert_not_awaited()

    async def test_screen_shows_the_escaped_reason_and_the_enable_button(self) -> None:
        await self.hold(shop_staff(SHOP_A), reason="<b>abuse</b>")
        callback = await self.open_screen(shop_staff(SHOP_A), "shb:1")
        text_out = callback.message.edit_text.await_args.args[0]
        self.assertIn("&lt;b&gt;abuse&lt;/b&gt;", text_out)
        markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
        datas = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn("shb:e:1", datas)
        self.assertIn("res:svc:101:1", datas)

    async def test_shop_sees_no_enable_button_on_an_owner_hold(self) -> None:
        await self.hold(OWNER)
        callback = await self.open_screen(shop_staff(SHOP_A), "shb:1")
        markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
        self.assertNotIn("shb:e:1", [b.callback_data for row in markup.inline_keyboard for b in row])

    async def test_reason_typed_after_access_was_lost_is_refused(self) -> None:
        state = SimpleNamespace(get_data=AsyncMock(return_value={"shb_service": 3}), clear=AsyncMock())
        message = SimpleNamespace(text=REASON, answer=AsyncMock())
        with patch.object(service_hold_bot, "hold_actor", new=AsyncMock(return_value=shop_staff(SHOP_A))):
            async with self.Session() as session:
                await service_hold_bot.shb_disable(message, state, session, SimpleNamespace(id=1))
        message.answer.assert_awaited_once_with(feedback.NO_ACCESS)
        self.assertIsNone(await self.row(3))
        self.assertEqual(self.panel.users[503]["status"], "active")

    def test_callback_parser_rejects_foreign_shapes(self) -> None:
        self.assertEqual(service_hold_bot._service_id("shb:d:5", verb="d"), 5)
        self.assertIsNone(service_hold_bot._service_id("shb:d:5", verb=""))
        self.assertIsNone(service_hold_bot._service_id("shb:x:5", verb="d"))
        self.assertIsNone(service_hold_bot._service_id("shb:" + "9" * 13, verb=""))


class ServiceHoldMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        spec = importlib.util.spec_from_file_location("hold_migration", ROOT / "alembic/versions/0175_service_holds.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE user_services (id INTEGER PRIMARY KEY, pg_username TEXT)"))
            conn.execute(text("INSERT INTO user_services VALUES (1, 'kept')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                indexes = {i["name"] for i in sa.inspect(conn).get_indexes("service_holds")}
                self.assertIn("uq_service_holds_open", indexes)
                migration.downgrade()
                self.assertNotIn("service_holds", sa.inspect(conn).get_table_names())
                self.assertEqual(conn.execute(text("SELECT pg_username FROM user_services")).scalar(), "kept")
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
