"""Customer trust: what counts, who may change it, and that every decision counts once in its own shop."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db.models import BotUser, CustomerTrustEvent, Payment, PaymentStatus, ShopStaffAction
from app.services import customer_trust as trust
from app.services.orders import approve_payment, reject_payment
from app.services.payment_voids import void_approved_payment
from app.services.receipt_reject_reasons import ReasonDraft, get_reason, update_reason
from app.services.staff_audit import ACTOR_SHOP_OWNER, ACTOR_STAFF, StaffActor
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine

SHOP, OTHER, BUYER, STRANGER = 41, 42, 7, 8
ACTOR = StaffActor(shop_id=SHOP, kind=ACTOR_SHOP_OWNER, user_id=SHOP, label="مالک")
KEY = "a" * 32
ROOT = Path(__file__).resolve().parents[1]


class TrustCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER, BUYER, STRANGER)
        self.next_id = 100
        # For the whole test: patches opened by approvals running at once would be undone out of order.
        cards = patch("app.services.orders._sync_payment_review_messages", AsyncMock())
        cards.start()
        self.addCleanup(cards.stop)

    async def topup(self, *, shop: int | None = SHOP, status: str = "pending", receipt: str | None = "photo") -> int:
        self.next_id += 1
        async with self.Session() as session:
            session.add(Payment(
                id=self.next_id, user_id=BUYER, amount=50_000, method="card", status=status, is_wallet_topup=True,
                wallet_shop_id=shop, receipt_file_id=receipt,
            ))
            await session.commit()
        return self.next_id

    async def reject(self, payment_id: int, code: str, *, shop: int | None = SHOP, actor: StaffActor | None = ACTOR):
        async with self.Session() as session:
            reason = await get_reason(session, shop, f"s.{code}")
            payment = await session.get(Payment, payment_id)
            await reject_payment(session, payment, 0, reason=reason, actor=actor, sync_review_cards=False)

    async def approve(self, payment_id: int, actor: StaffActor | None = ACTOR) -> None:
        async with self.Session() as session:
            await approve_payment(session, await session.get(Payment, payment_id), 0, actor=actor)

    async def standing(self, shop: int | None = SHOP, **kwargs) -> trust.Trust:
        async with self.Session() as session:
            return await trust.trust_of(session, shop, BUYER, **kwargs)

    async def run_with(self, call, *args, **kwargs):
        async with self.Session() as session:
            result = await call(session, *args, **kwargs)
            await session.commit()
            return result

    async def add(self, delta: int, *, kind: str = "manual", days_ago: int = 0, shop: int | None = SHOP) -> None:
        async with self.Session() as session:
            session.add(CustomerTrustEvent(
                user_id=BUYER, shop_id=shop, kind=kind, delta=delta, title="t", actor="a",
                created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
            ))
            await session.commit()


class ScoreTests(TrustCase):
    async def test_a_gateway_record_is_not_a_receipt_a_customer_sent(self) -> None:
        for reference in ("psp:zarinpal:123", "card_auto:awaiting:9", "stars:abc"):
            with self.subTest(reference=reference):
                await self.approve(await self.topup(receipt=reference))
                await self.reject(await self.topup(receipt=reference), "fake")
                paid = await self.topup(status="approved", receipt=reference)
                with self.assertRaisesRegex(trust.TrustError, trust.NOT_JUDGED):
                    await self.run_with(trust.flag_fake, SHOP, paid, ACTOR)
        self.assertEqual(await self.standing(), trust.Trust())

    async def test_a_customer_without_events_starts_normal(self) -> None:
        self.assertEqual(await self.standing(), trust.Trust(70, "normal", 0, 0))

    async def test_levels_change_exactly_at_their_limits(self) -> None:
        for total, level in ((10, "trusted"), (9, "normal"), (-20, "normal"), (-21, "suspicious"),
                             (-45, "suspicious"), (-46, "risky")):
            with self.subTest(total=total):
                async with self.Session() as session:
                    await session.execute(sa.delete(CustomerTrustEvent))
                    await session.commit()
                await self.add(max(-50, total))
                standing = await self.standing()
                self.assertEqual((standing.score, standing.level), (70 + total, level))

    async def test_the_score_stays_between_zero_and_hundred(self) -> None:
        for _ in range(3):
            await self.add(-50)
        self.assertEqual((await self.standing()).score, 0)
        for _ in range(6):
            await self.add(50)
        self.assertEqual((await self.standing()).score, 100)

    async def test_a_fake_keeps_the_customer_low_and_two_make_them_risky(self) -> None:
        await self.add(50)
        await self.add(-40, kind="fake", days_ago=100)
        self.assertEqual((await self.standing()).level, "suspicious")
        await self.add(-1, kind="fake")
        self.assertEqual((await self.standing()).level, "suspicious", "one of the two is older than 90 days")
        await self.add(-1, kind="fake")
        self.assertEqual((await self.standing()).level, "risky")

    async def test_an_expired_penalty_stops_counting_without_any_job(self) -> None:
        await self.reject(await self.topup(), "unreadable")
        self.assertEqual((await self.standing()).score, 68)
        later = datetime.now(timezone.utc) + timedelta(days=31)
        self.assertEqual(await self.standing(now=later), trust.Trust(70, "normal", 0, 0))


class DecisionTests(TrustCase):
    async def test_a_rejection_counts_once_and_only_in_its_shop(self) -> None:
        payment_id = await self.topup()
        await self.reject(payment_id, "not_received")
        with self.assertRaises(ValueError):
            await self.reject(payment_id, "fake")
        self.assertEqual(await self.standing(), trust.Trust(55, "normal", 1, 0))
        for shop in (OTHER, None):
            self.assertEqual((await self.standing(shop)).score, 70)

    async def test_the_shops_own_penalty_is_used_and_later_changes_do_not_touch_the_past(self) -> None:
        async with self.Session() as session:
            await update_reason(session, SHOP, "s.unreadable", ReasonDraft("", "متن", 20, None))
            await session.commit()
        await self.reject(await self.topup(), "unreadable")
        async with self.Session() as session:
            await update_reason(session, SHOP, "s.unreadable", ReasonDraft("", "متن", 0, 30))
            await session.commit()
        self.assertEqual((await self.standing()).score, 50)

    async def test_decisions_nobody_made_and_neutral_reasons_record_nothing(self) -> None:
        await self.reject(await self.topup(), "customer_cancel")
        await self.reject(await self.topup(receipt=None), "not_received")
        async with self.Session() as session:
            payment = await session.get(Payment, await self.topup())
            await reject_payment(session, payment, 0, actor=ACTOR, sync_review_cards=False)
        await self.approve(await self.topup(), actor=None)
        await self.approve(await self.topup(receipt="stars:1"))
        self.assertEqual(await self.standing(), trust.Trust())

    async def test_approvals_add_a_little_up_to_the_cap(self) -> None:
        await self.approve(await self.topup())
        self.assertEqual((await self.standing()).score, 72)
        ids = [await self.topup() for _ in range(6)]
        await asyncio.gather(*(self.approve(payment_id) for payment_id in ids))
        self.assertEqual((await self.standing()).score, 80)

    async def test_a_reviewer_earns_nothing_from_their_own_receipt(self) -> None:
        own = StaffActor(shop_id=SHOP, kind=ACTOR_STAFF, user_id=BUYER, label="خودش")
        await self.approve(await self.topup(), actor=own)
        self.assertEqual((await self.standing()).score, 70)

    async def void(self, payment_id: int, **kwargs) -> None:
        async with self.Session() as session:
            await void_approved_payment(session, payment_id, shop_id=SHOP, actor="tg:1", reason="دلیل", **kwargs)

    async def test_voiding_takes_the_bonus_back_and_records_a_fake_only_when_said(self) -> None:
        first, second = await self.topup(), await self.topup()
        await self.approve(first)
        await self.approve(second)
        await self.void(first)
        self.assertEqual(await self.standing(), trust.Trust(72, "normal", 0, 0))
        await self.void(second, is_fake=True)
        self.assertEqual(await self.standing(), trust.Trust(30, "suspicious", 0, 1, 1))

    async def test_a_void_that_fails_leaves_the_score_alone(self) -> None:
        payment_id = await self.topup()
        await self.approve(payment_id)
        async with self.Session() as session:
            await session.execute(sa.text("UPDATE shop_wallets SET balance = 0"))
            await session.commit()
        with self.assertRaises(ValueError):
            await self.void(payment_id, is_fake=True)
        self.assertEqual((await self.standing()).score, 72)


class StaffChangeTests(TrustCase):
    async def member(self) -> None:
        async with self.Session() as session:
            (await session.get(BotUser, BUYER)).reseller_id = SHOP
            await session.commit()

    async def test_a_fake_found_later_replaces_the_milder_reason_once(self) -> None:
        payment_id = await self.topup()
        await self.reject(payment_id, "unreadable")
        results = await asyncio.gather(
            *(self.run_with(trust.flag_fake, SHOP, payment_id, ACTOR) for _ in range(3)), return_exceptions=True
        )
        self.assertEqual(sorted(type(result).__name__ for result in results), ["TrustError", "TrustError", "int"])
        self.assertEqual(await self.standing(), trust.Trust(30, "suspicious", 0, 1, 1))

    async def test_a_fake_needs_a_decided_receipt_of_the_same_shop(self) -> None:
        pending, decided = await self.topup(), await self.topup(status=PaymentStatus.APPROVED.value)
        without_photo = await self.topup(status=PaymentStatus.APPROVED.value, receipt=None)
        for shop, payment_id in ((SHOP, pending), (SHOP, without_photo), (OTHER, decided), (None, decided), (SHOP, 9999)):
            with self.subTest(shop=shop, payment=payment_id), self.assertRaises(trust.TrustError):
                await self.run_with(trust.flag_fake, shop, payment_id, ACTOR)
        self.assertEqual((await self.standing()).score, 70)

    async def test_an_event_is_undone_once_and_only_by_its_own_shop(self) -> None:
        await self.reject(await self.topup(), "not_received")
        async with self.Session() as session:
            event_id = await session.scalar(sa.select(CustomerTrustEvent.id))
        undo = trust.reverse_event
        for shop, user in ((OTHER, BUYER), (None, BUYER), (SHOP, STRANGER)):
            with self.assertRaises(trust.TrustError):
                await self.run_with(undo, shop, user, event_id, note="اشتباه", actor=ACTOR)
        self.assertEqual((await self.standing()).score, 55)
        await self.run_with(undo, SHOP, BUYER, event_id, note="اشتباه", actor=ACTOR)
        self.assertEqual(await self.standing(), trust.Trust())
        with self.assertRaises(trust.TrustError):
            await self.run_with(undo, SHOP, BUYER, event_id, note="اشتباه", actor=ACTOR)
        async with self.Session() as session:
            self.assertEqual(
                (await session.scalars(sa.select(ShopStaffAction.action).where(ShopStaffAction.action.like("trust%")))).all(),
                ["trust_reverse"],
            )

    async def test_a_change_by_hand_counts_once_per_form(self) -> None:
        await self.member()
        await asyncio.gather(*(
            self.run_with(trust.adjust, SHOP, BUYER, 10, note="شناخته‌شده", request_key=KEY, actor=ACTOR) for _ in range(3)
        ))
        self.assertEqual((await self.standing()).score, 80)

    async def test_a_change_by_hand_is_refused_out_of_range_or_outside_the_shop(self) -> None:
        await self.member()
        for delta in (0, 31, -31, True, 1.5, float("nan"), "5"):
            with self.subTest(delta=delta), self.assertRaises(trust.TrustError):
                await self.run_with(trust.adjust, SHOP, BUYER, delta, note="n", request_key=KEY, actor=ACTOR)
        for user in (STRANGER, SHOP, 9999):
            with self.subTest(user=user), self.assertRaises(trust.TrustError):
                await self.run_with(trust.adjust, SHOP, user, 5, note="n", request_key=KEY, actor=ACTOR)
        with self.assertRaises(trust.TrustError):
            await self.run_with(trust.viewable_customer, SHOP, STRANGER)


class ListTests(TrustCase):
    async def test_the_list_and_report_show_one_shop_and_treat_wildcards_as_text(self) -> None:
        await self.reject(await self.topup(), "not_received")
        await self.reject(await self.topup(), "not_received")
        await self.reject(await self.topup(shop=OTHER), "fake", shop=OTHER)
        rows, total = await self.run_with(trust.list_customers, SHOP)
        self.assertEqual((total, rows[0].user.id, rows[0].trust.score, rows[0].trust.level), (1, BUYER, 40, "suspicious"))
        self.assertEqual((await self.run_with(trust.list_customers, SHOP, level="risky"))[1], 0)
        self.assertEqual((await self.run_with(trust.list_customers, SHOP, query="%"))[1], 0)
        self.assertEqual(await self.run_with(trust.reason_report, SHOP), [("مبلغ به حساب نرسیده", 2)])
        self.assertEqual((await self.run_with(trust.level_counts, SHOP))["suspicious"], 1)
        self.assertEqual(await self.run_with(trust.list_customers, None), ([], 0))
        self.assertEqual(await self.run_with(trust.fakes_elsewhere, BUYER), 1)


class MigrationTests(unittest.TestCase):
    def test_upgrade_runs_twice_and_downgrade_keeps_payments(self) -> None:
        path = ROOT / "alembic/versions/0184_customer_trust_events.py"
        spec = importlib.util.spec_from_file_location("customer_trust_migration", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        add = "INSERT INTO customer_trust_events (user_id, kind, delta, title, payment_id, actor, reversed_at) VALUES (7, 'reject', -5, 't', 1, 'a', {})"
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE payments (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO bot_users VALUES (7)"))
            conn.execute(sa.text("INSERT INTO payments VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                module.upgrade()
                conn.execute(sa.text(add.format("now()")))
                conn.execute(sa.text(add.format("NULL")))
                module.upgrade()
                self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM customer_trust_events")).scalar(), 2)
                with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(sa.text(add.format("NULL")))
                module.downgrade()
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("customer_trust_events"))
            self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM payments")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
