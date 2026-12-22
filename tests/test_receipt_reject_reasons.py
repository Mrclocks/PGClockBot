"""Receipt rejection reasons: the catalog of each shop, its limits, and the move from the old text setting."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from dataclasses import replace
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db.models import Order, Payment, PaymentReceiptFingerprint
from app.services import receipt_reject_reasons as reasons
from app.services.receipt_reject_reasons import ReasonDraft, RejectReasonError
from tests.postgres_support import PostgresTestCase, add_rows, add_shop_users, scoped_sync_engine

SHOP, OTHER = 41, 42
ROOT = Path(__file__).resolve().parents[1]


class CatalogTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER)

    async def run_with(self, call, *args, **kwargs):
        async with self.Session() as session:
            result = await call(session, *args, **kwargs)
            await session.commit()
            return result

    async def refs(self, shop_id: int | None, **kwargs) -> list[str]:
        return [reason.ref for reason in await self.run_with(reasons.list_reasons, shop_id, **kwargs)]

    async def test_every_built_in_reason_is_offered_and_the_neutral_one_never_is(self) -> None:
        refs = await self.refs(None)
        self.assertEqual(refs, [reason.ref for reason in reasons.SYSTEM_REASONS])
        self.assertNotIn(reasons.STAFF_CLEANUP.ref, refs)
        with self.assertRaises(RejectReasonError):
            await self.run_with(reasons.get_reason, None, reasons.STAFF_CLEANUP.ref)

    async def test_a_shops_reason_is_invisible_to_every_other_shop(self) -> None:
        own = await self.run_with(reasons.create_reason, SHOP, ReasonDraft("کارت شخص دیگر", "از کارت خودتان واریز کنید."))
        self.assertIn(own.ref, await self.refs(SHOP))
        for shop in (OTHER, None):
            self.assertNotIn(own.ref, await self.refs(shop))
            for call, args in (
                (reasons.get_reason, ()), (reasons.remove_reason, ()), (reasons.set_enabled, (False,)),
                (reasons.update_reason, (ReasonDraft("x", "y"),)),
            ):
                with self.subTest(shop=shop, call=call.__name__), self.assertRaises(RejectReasonError):
                    await self.run_with(call, shop, own.ref, *args)
        self.assertTrue((await self.run_with(reasons.get_reason, SHOP, own.ref)).is_enabled)

    async def test_changing_a_built_in_reason_changes_it_for_that_shop_only_and_can_be_undone(self) -> None:
        stored = await self.run_with(reasons.get_reason, SHOP, "s.fake")
        changed = replace(reasons.draft_of(stored), title="عنوان تازه", customer_text="متن فروشگاه")
        await self.run_with(reasons.update_reason, SHOP, "s.fake", changed)
        mine = await self.run_with(reasons.get_reason, SHOP, "s.fake")
        self.assertEqual((mine.title, mine.customer_text, mine.is_changed), (stored.title, "متن فروشگاه", True))
        self.assertTrue(mine.needs_confirmation, "a shop cannot lose the confirmation of a serious reason")
        for other in (OTHER, None):
            self.assertEqual((await self.run_with(reasons.get_reason, other, "s.fake")).customer_text, stored.customer_text)
        self.assertFalse(await self.run_with(reasons.remove_reason, SHOP, "s.fake"))
        self.assertEqual(await self.run_with(reasons.get_reason, SHOP, "s.fake"), stored)

    async def test_a_hidden_reason_cannot_be_used_and_one_always_stays(self) -> None:
        refs = await self.refs(SHOP)
        for ref in refs[:-1]:
            await self.run_with(reasons.set_enabled, SHOP, ref, False)
        with self.assertRaises(RejectReasonError):
            await self.run_with(reasons.get_reason, SHOP, refs[0])
        with self.assertRaisesRegex(RejectReasonError, "دست‌کم"):
            await self.run_with(reasons.set_enabled, SHOP, refs[-1], False)
        self.assertEqual(await self.refs(SHOP), refs[-1:])

    async def test_values_out_of_range_are_refused(self) -> None:
        good = ReasonDraft("عنوان", "متن", 5, 30)
        bad = [
            replace(good, title=" "), replace(good, title="x" * 61), replace(good, customer_text=""),
            replace(good, customer_text="x" * 301),
            *(replace(good, penalty=value) for value in (-1, 51, True, 1.5, float("nan"), "5", None)),
            *(replace(good, duration_days=value) for value in (0, 731, True, float("inf"), "30")),
        ]
        for draft in bad:
            with self.subTest(draft=draft), self.assertRaises(RejectReasonError):
                await self.run_with(reasons.create_reason, SHOP, draft)
        self.assertEqual(len(await self.refs(SHOP)), len(reasons.SYSTEM_REASONS))

    async def test_two_staff_saving_at_once_never_pass_the_cap(self) -> None:
        for number in range(reasons.MAX_CUSTOM_REASONS - 1):
            await self.run_with(reasons.create_reason, SHOP, ReasonDraft(f"r{number}", "متن"))
        results = await asyncio.gather(
            *(self.run_with(reasons.create_reason, SHOP, ReasonDraft(f"last{n}", "متن")) for n in range(3)),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(result, RejectReasonError) for result in results), 2)

    async def test_a_forged_reference_is_refused(self) -> None:
        for ref in ("", None, 5, "fake", "s.", "s.nope", "c.0", "c.99999999999", "s.fake'--", "s.fake\n"):
            with self.subTest(ref=ref), self.assertRaises(RejectReasonError):
                await self.run_with(reasons.get_reason, SHOP, ref)


class ReusedReceiptTests(PostgresTestCase):
    async def first_reason(self, *, other_status: str, other_user: int) -> str:
        await add_shop_users(self.Session, 7, 8)
        async with self.Session() as session:
            await add_rows(session, [
                Order(id=1, user_id=7, amount=10, status="rejected"),
                Payment(id=1, user_id=other_user, amount=10, method="card", status=other_status),
                Payment(id=2, user_id=7, amount=10, method="card", status="pending"),
                PaymentReceiptFingerprint(payment_id=1, sha256="a" * 64, file_unique_id="u1"),
                PaymentReceiptFingerprint(payment_id=2, sha256="a" * 64, file_unique_id="u2"),
            ])
            await session.commit()
            offered = await reasons.reasons_for_review(session, await session.get(Payment, 2), None)
        return offered[0].code

    async def test_an_image_that_already_paid_suggests_reused_first(self) -> None:
        self.assertEqual(await self.first_reason(other_status="approved", other_user=7), "reused")

    async def test_an_image_from_another_customer_suggests_reused_first(self) -> None:
        self.assertEqual(await self.first_reason(other_status="rejected", other_user=8), "reused")

    async def test_sending_the_same_rejected_receipt_again_is_not_reuse(self) -> None:
        self.assertNotEqual(await self.first_reason(other_status="rejected", other_user=7), "reused")


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        path = ROOT / "alembic/versions/0183_receipt_reject_reasons.py"
        spec = importlib.util.spec_from_file_location("receipt_reject_reasons_migration", path)
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.engine = scoped_sync_engine()
        self.addCleanup(self.engine.dispose)

    def run_step(self, conn: sa.Connection, name: str) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(self.module, name)()

    def test_own_lines_move_once_and_payments_survive_the_downgrade(self) -> None:
        shipped = sorted(self.module.SHIPPED_LINES)[0]
        with self.engine.begin() as conn:
            for statement in (
                "CREATE TABLE bot_users (id INTEGER PRIMARY KEY)",
                "CREATE TABLE payments (id INTEGER PRIMARY KEY)",
                "CREATE TABLE settings (key VARCHAR(128), value TEXT)",
                "CREATE TABLE reseller_settings (reseller_user_id INTEGER, key VARCHAR(128), value TEXT)",
                "INSERT INTO bot_users VALUES (41)", "INSERT INTO payments VALUES (1)",
            ):
                conn.execute(sa.text(statement))
            key = {"key": "payment_reject_reasons"}
            conn.execute(sa.text("INSERT INTO settings VALUES (:key, :v)"), key | {"v": f"{shipped}\nدلیل پلتفرم"})
            long_line = "ب" * 100
            conn.execute(
                sa.text("INSERT INTO reseller_settings VALUES (41, :key, :v)"), key | {"v": f"{long_line}\n\n{long_line}"}
            )
            self.run_step(conn, "upgrade")
            self.run_step(conn, "upgrade")
            rows = conn.execute(sa.text(
                "SELECT shop_id, title, customer_text, penalty, is_enabled FROM receipt_reject_reasons ORDER BY id"
            )).all()
            self.assertEqual(
                [tuple(row) for row in rows],
                [(None, "دلیل پلتفرم", "دلیل پلتفرم", 0, True), (41, "ب" * 60, long_line, 0, True)],
            )
            duplicate = "INSERT INTO receipt_reject_reasons (shop_id, system_code, title, customer_text) VALUES (41, 'fake', 'a', 'b')"
            conn.execute(sa.text(duplicate))
            with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(sa.text(duplicate))
            self.run_step(conn, "downgrade")
            self.assertFalse(sa.inspect(conn).has_table("receipt_reject_reasons"))
            self.assertEqual([c["name"] for c in sa.inspect(conn).get_columns("payments")], ["id"])
            self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM payments")).scalar(), 1)
            self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM settings")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
