"""Admin wallet adjust — positive amount + credit/debit mode."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.postgres_support import scoped_async_engine


class ParseAdminWalletAmountTests(unittest.TestCase):
    def test_positive_and_persian(self):
        from app.services.bot_user_admin import parse_admin_wallet_amount

        self.assertEqual(parse_admin_wallet_amount("50000"), 50000)
        self.assertEqual(parse_admin_wallet_amount("۵۰۰۰۰"), 50000)
        self.assertEqual(parse_admin_wallet_amount("+1000"), 1000)

    def test_rejects_signed_float_and_empty(self):
        from app.services.bot_user_admin import parse_admin_wallet_amount

        for raw in ("-50000", "−۵۰۰۰۰", "12.5", "1e3", "", "-", "0"):
            with self.assertRaises(ValueError):
                parse_admin_wallet_amount(raw)


class ParseAdminWalletModeTests(unittest.TestCase):
    def test_modes(self):
        from app.services.bot_user_admin import parse_admin_wallet_mode

        self.assertEqual(parse_admin_wallet_mode("credit"), "credit")
        self.assertEqual(parse_admin_wallet_mode("debit"), "debit")
        self.assertEqual(parse_admin_wallet_mode("افزایش"), "credit")
        self.assertEqual(parse_admin_wallet_mode("کاهش"), "debit")
        with self.assertRaises(ValueError):
            parse_admin_wallet_mode("")
        with self.assertRaises(ValueError):
            parse_admin_wallet_mode("noop")


class AdminWalletAdjustServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_credit_rejects_bool(self):
        from app.services.bot_user_admin import admin_credit_user_wallet

        with self.assertRaises(ValueError):
            await admin_credit_user_wallet(AsyncMock(), MagicMock(), True, actor="a")

    async def test_debit_rejects_non_positive_and_over_cap(self):
        from app.services.bot_user_admin import (
            MAX_ADMIN_WALLET_DEBIT,
            admin_debit_user_wallet,
        )

        with self.assertRaises(ValueError):
            await admin_debit_user_wallet(AsyncMock(), MagicMock(), 0, actor="a")
        with self.assertRaises(ValueError):
            await admin_debit_user_wallet(AsyncMock(), MagicMock(), -1, actor="a")
        with self.assertRaises(ValueError):
            await admin_debit_user_wallet(
                AsyncMock(), MagicMock(), MAX_ADMIN_WALLET_DEBIT + 1, actor="a"
            )

    async def test_adjust_dispatches_by_mode(self):
        from app.services.bot_user_admin import admin_adjust_user_wallet

        user = MagicMock(id=3, wallet_balance=10_000)
        session = AsyncMock()
        with (
            patch(
                "app.services.bot_user_admin.admin_credit_user_wallet",
                AsyncMock(return_value=user),
            ) as credit,
            patch(
                "app.services.bot_user_admin.admin_debit_user_wallet",
                AsyncMock(return_value=user),
            ) as debit,
        ):
            await admin_adjust_user_wallet(
                session, user, 5000, mode="credit", actor="admin"
            )
            credit.assert_awaited_once()
            debit.assert_not_awaited()
            credit.reset_mock()
            await admin_adjust_user_wallet(
                session, user, 5000, mode="debit", actor="admin"
            )
            debit.assert_awaited_once()
            self.assertEqual(debit.await_args.args[2], 5000)
            credit.assert_not_awaited()

    async def test_adjust_rejects_zero_and_below_floor(self):
        from app.services.bot_user_admin import admin_adjust_user_wallet

        with self.assertRaises(ValueError):
            await admin_adjust_user_wallet(
                AsyncMock(), MagicMock(), 0, mode="credit", actor="a"
            )
        with self.assertRaises(ValueError):
            await admin_adjust_user_wallet(
                AsyncMock(), MagicMock(), 500, mode="debit", actor="a"
            )

    async def test_debit_calls_wallet_service(self):
        from app.services.bot_user_admin import admin_debit_user_wallet

        user = MagicMock(id=3, wallet_balance=20_000)
        with patch(
            "app.services.bot_user_admin.debit_wallet",
            AsyncMock(return_value=user),
        ) as debit:
            out = await admin_debit_user_wallet(
                AsyncMock(), user, 5000, actor="admin", note="fix"
            )
        self.assertIs(out, user)
        debit.assert_awaited()
        args = debit.await_args
        self.assertEqual(args.args[2], 5000)
        self.assertIn("کسر ادمین", args.args[3])
        self.assertIn("fix", args.args[3])


class AdminWalletDebitIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.db import Base
        import app.db.models  # noqa: F401

        self._tmpdir = tempfile.TemporaryDirectory()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self._tmpdir.cleanup()

    async def _user(self, session, *, balance: int = 0):
        from app.db.models import BotUser, Role

        row = BotUser(
            telegram_id=900_001,
            role=Role.USER.value,
            wallet_balance=balance,
            referral_code="ref900001",
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return row

    async def test_debit_reduces_balance_and_ledger(self):
        from app.db.models import WalletTransaction
        from app.services.bot_user_admin import admin_adjust_user_wallet
        from sqlalchemy import select

        async with self.Session() as session:
            user = await self._user(session, balance=50_000)
            await admin_adjust_user_wallet(
                session, user, 20_000, mode="debit", actor="test", note="fix"
            )
            await session.refresh(user)
            self.assertEqual(user.wallet_balance, 30_000)
            tx = (
                await session.execute(
                    select(WalletTransaction)
                    .where(WalletTransaction.user_id == user.id)
                    .order_by(WalletTransaction.id.desc())
                )
            ).scalars().first()
            self.assertIsNotNone(tx)
            self.assertEqual(tx.amount, -20_000)
            self.assertEqual(tx.balance_after, 30_000)
            self.assertIn("کسر ادمین", tx.reason)

    async def test_debit_fails_closed_on_shortfall(self):
        from app.services.bot_user_admin import admin_adjust_user_wallet

        async with self.Session() as session:
            user = await self._user(session, balance=5_000)
            with self.assertRaises(ValueError) as ctx:
                await admin_adjust_user_wallet(
                    session, user, 20_000, mode="debit", actor="test"
                )
            self.assertIn("موجودی", str(ctx.exception))
            await session.refresh(user)
            self.assertEqual(user.wallet_balance, 5_000)

    async def test_credit_still_works(self):
        from app.services.bot_user_admin import admin_adjust_user_wallet

        async with self.Session() as session:
            user = await self._user(session, balance=1_000)
            await admin_adjust_user_wallet(
                session, user, 4_000, mode="credit", actor="test"
            )
            await session.refresh(user)
            self.assertEqual(user.wallet_balance, 5_000)


class AdminWalletAdjustUiContractTests(unittest.TestCase):
    def test_template_mode_buttons(self):
        edit = Path("app/web/templates/_user_edit_body.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("تنظیم کیف پول", edit)
        self.assertIn("wallet_adjust_form", edit)
        form = Path("app/web/templates/_wallet_adjust_form.html").read_text(encoding="utf-8")
        self.assertIn('name="mode" value="debit"', form)
        self.assertIn('name="mode" value="credit"', form)
        self.assertIn("wallet-adjust-modes", form)
        self.assertIn("wallet-mode-btn--debit", form)
        self.assertIn("wallet-mode-btn--credit", form)
        self.assertIn("user-edit-wallet-pill", edit)
        self.assertIn("is-positive", edit)
        self.assertIn("user-edit-wallet-delete-warn", edit)
        self.assertIn("user-edit-wallet-delete-warn-amt", edit)
        self.assertIn("user-edit-wallet-delete-warn-note", edit)
        self.assertNotIn("مبلغ منفی", edit)
        self.assertNotIn("-۵۰,۰۰۰", edit)

    def test_route_uses_mode(self):
        pages = Path("app/api/user_pages.py").read_text(encoding="utf-8")
        self.assertIn("admin_adjust_user_wallet", pages)
        self.assertIn("parse_admin_wallet_mode", pages)
        self.assertIn("mode=mode", pages)

    def test_bot_has_credit_and_debit_entry(self):
        wallet = Path("app/bot/handlers/admin_wallet_adjust.py").read_text(encoding="utf-8")
        self.assertIn("adm_users_wallet_debit_ask", wallet)
        self.assertIn("admin_wallet_mode", wallet)
        self.assertIn("user_wallet_reason", wallet)
        ask = wallet.split("async def _adm_users_wallet_adjust_ask", 1)[1].split(
            "async def ", 1
        )[0]
        self.assertNotIn("منفی = کسر", ask)
        self.assertNotIn("• منفی", ask)
        self.assertIn("عدد مثبت", ask)
        kb = Path("app/bot/keyboards.py").read_text(encoding="utf-8")
        self.assertIn("adm:users:wcredit:", kb)
        self.assertIn("adm:users:wdebit:", kb)
        # Wallet direction buttons share a row; services is not crammed in with them.
        wallet_row = kb.split("افزایش کیف", 1)[1].split("سرویس", 1)[0]
        self.assertIn("wdebit:", wallet_row)
        self.assertNotIn("svcs:", wallet_row)

    def test_css_mode_grid(self):
        css = Path("app/web/static/panel.css").read_text(encoding="utf-8")
        self.assertIn(".wallet-adjust-modes", css)
        block = css.split(".wallet-adjust-modes {", 1)[1].split("}", 1)[0]
        self.assertIn("grid-template-columns: 1fr 1fr", block)
        self.assertIn("grid-column: 1 / -1", block)
        self.assertIn(".wallet-mode-btn--credit", css)
        self.assertIn(".wallet-mode-btn--debit", css)
        credit = css.split(".wallet-mode-btn--credit {", 1)[1].split("}", 1)[0]
        debit = css.split(".wallet-mode-btn--debit {", 1)[1].split("}", 1)[0]
        self.assertIn("--ok", credit)
        self.assertIn("--destructive", debit)
        pill = css.split(".user-edit-wallet-pill.is-positive {", 1)[1].split("}", 1)[0]
        self.assertIn("var(--ok)", pill)

    def test_confirm_preserves_submitter_mode(self):
        js = Path("app/web/static/panel.js").read_text(encoding="utf-8")
        self.assertIn("const submitter = e.submitter", js)
        self.assertIn("overrides[submitter.name] = submitter.value", js)


if __name__ == "__main__":
    unittest.main()


class PlatformWalletIdempotencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.db import Base
        import app.db.models  # noqa: F401
        from app.db.models import BotUser, Role

        self._tmpdir = tempfile.TemporaryDirectory()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add(
                BotUser(
                    id=1,
                    telegram_id=101,
                    referral_code="u1",
                    role=Role.USER.value,
                    wallet_balance=10_000,
                )
            )
            session.add(
                BotUser(
                    id=2,
                    telegram_id=202,
                    referral_code="u2",
                    role=Role.USER.value,
                    wallet_balance=50_000,
                )
            )
            await session.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self._tmpdir.cleanup()

    async def test_same_request_key_credits_once(self):
        import secrets

        from app.db.models import BotUser, WalletTransaction
        from app.services.bot_user_admin import admin_adjust_user_wallet
        from sqlalchemy import func, select

        key = secrets.token_hex(8)
        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            first = await admin_adjust_user_wallet(
                session, user, 5_000, mode="credit", actor="a", note="once", request_key=key
            )
            again = await admin_adjust_user_wallet(
                session, user, 5_000, mode="credit", actor="a", note="once", request_key=key
            )
            await session.refresh(user)
            count = await session.scalar(
                select(func.count()).select_from(WalletTransaction).where(
                    WalletTransaction.user_id == 1
                )
            )
        self.assertFalse(first.replayed)
        self.assertTrue(again.replayed)
        self.assertEqual(first.balance_after, 15_000)
        self.assertEqual(again.balance_after, 15_000)
        self.assertEqual(int(user.wallet_balance or 0), 15_000)
        self.assertEqual(int(count or 0), 1)

    async def test_concurrent_same_key_credits_once(self):
        import asyncio
        import secrets

        from app.db.models import BotUser, WalletTransaction
        from app.services.bot_user_admin import admin_adjust_user_wallet
        from sqlalchemy import func, select

        key = secrets.token_hex(8)

        async def once() -> int:
            async with self.Session() as session:
                user = await session.get(BotUser, 1)
                change = await admin_adjust_user_wallet(
                    session, user, 3_000, mode="credit", actor="a", note="race", request_key=key
                )
                return change.balance_after

        balances = await asyncio.gather(once(), once())
        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            from app.services.bot_user_admin import build_admin_wallet_idempotency_key

            expected_key = build_admin_wallet_idempotency_key(
                request_key=key, user_id=1, mode="credit", shop_id=None
            )
            count = await session.scalar(
                select(func.count()).select_from(WalletTransaction).where(
                    WalletTransaction.user_id == 1,
                    WalletTransaction.idempotency_key == expected_key,
                )
            )
        self.assertEqual(int(user.wallet_balance or 0), 13_000)
        self.assertEqual(int(count or 0), 1)
        self.assertTrue(all(b == 13_000 for b in balances))

    async def test_replay_after_a_peer_committed_reports_the_current_balance(self):
        """A repeat whose user was loaded before the first submit committed must not show the old balance."""
        import secrets

        from app.db.models import BotUser
        from app.services.bot_user_admin import admin_adjust_user_wallet

        key = secrets.token_hex(8)
        async with self.Session() as late:
            stale_user = await late.get(BotUser, 1)
            await late.commit()
            async with self.Session() as first:
                await admin_adjust_user_wallet(
                    first, await first.get(BotUser, 1), 3_000, mode="credit", actor="a", note="race", request_key=key
                )
            change = await admin_adjust_user_wallet(
                late, stale_user, 3_000, mode="credit", actor="a", note="race", request_key=key
            )
        self.assertTrue(change.replayed)
        self.assertEqual(change.balance_after, 13_000)

    async def test_same_nonce_does_not_collide_across_users_or_shops(self):
        """Identical form nonces for different users/shops must not share a ledger key."""
        from app.db.models import BotUser, ShopWallet, WalletTransaction
        from app.services.bot_user_admin import (
            admin_adjust_user_wallet,
            build_admin_wallet_idempotency_key,
        )
        from app.services.wallet import get_wallet_balance
        from sqlalchemy import func, select

        nonce = "aabbccddeeff0011"
        key_user1 = build_admin_wallet_idempotency_key(
            request_key=nonce, user_id=1, mode="credit", shop_id=None
        )
        key_user2 = build_admin_wallet_idempotency_key(
            request_key=nonce, user_id=2, mode="credit", shop_id=None
        )
        key_shop = build_admin_wallet_idempotency_key(
            request_key=nonce, user_id=1, mode="credit", shop_id=2
        )
        key_debit = build_admin_wallet_idempotency_key(
            request_key=nonce, user_id=1, mode="debit", shop_id=None
        )
        self.assertNotEqual(key_user1, key_user2)
        self.assertNotEqual(key_user1, key_shop)
        self.assertNotEqual(key_user1, key_debit)

        async with self.Session() as session:
            session.add(ShopWallet(user_id=1, reseller_id=2, balance=0))
            await session.commit()
            u1 = await session.get(BotUser, 1)
            u2 = await session.get(BotUser, 2)
            a = await admin_adjust_user_wallet(
                session, u1, 1_000, mode="credit", actor="a", note="u1", request_key=nonce
            )
            b = await admin_adjust_user_wallet(
                session, u2, 1_000, mode="credit", actor="a", note="u2", request_key=nonce
            )
            c = await admin_adjust_user_wallet(
                session,
                u1,
                1_000,
                mode="credit",
                actor="a",
                note="shop",
                request_key=nonce,
                shop_id=2,
                min_abs=1_000,
            )
            await session.refresh(u1)
            await session.refresh(u2)
            shop_bal = await get_wallet_balance(session, 1, shop_id=2)
            rows = await session.scalar(select(func.count()).select_from(WalletTransaction))
        self.assertFalse(a.replayed)
        self.assertFalse(b.replayed)
        self.assertFalse(c.replayed)
        self.assertEqual(int(u1.wallet_balance or 0), 11_000)
        self.assertEqual(int(u2.wallet_balance or 0), 51_000)
        self.assertEqual(int(shop_bal), 1_000)
        self.assertEqual(int(rows or 0), 3)

    async def test_different_keys_apply_separately(self):
        import secrets

        from app.db.models import BotUser
        from app.services.bot_user_admin import admin_adjust_user_wallet

        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            a = await admin_adjust_user_wallet(
                session, user, 2_000, mode="credit", actor="a", note="a", request_key=secrets.token_hex(8)
            )
            b = await admin_adjust_user_wallet(
                session, user, 2_000, mode="credit", actor="a", note="b", request_key=secrets.token_hex(8)
            )
            await session.refresh(user)
        self.assertFalse(a.replayed)
        self.assertFalse(b.replayed)
        self.assertEqual(int(user.wallet_balance or 0), 14_000)

    async def test_other_customer_balance_unchanged(self):
        import secrets

        from app.db.models import BotUser
        from app.services.bot_user_admin import admin_adjust_user_wallet

        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            await admin_adjust_user_wallet(
                session, user, 1_000, mode="debit", actor="a", note="only-1", request_key=secrets.token_hex(8)
            )
            other = await session.get(BotUser, 2)
            self.assertEqual(int(other.wallet_balance or 0), 50_000)

    async def test_web_replay_skips_second_notice(self):
        import secrets

        from fastapi import FastAPI
        import httpx
        from app.api.user_pages import register_user_pages
        from app.db.models import BotUser

        staff = {
            "role": "admin",
            "username": "root",
            "org_principal_id": 1,
            "org_depth": 0,
            "org_parent_id": None,
            "org_status": "active",
        }

        async def get_db():
            async with self.Session() as session:
                yield session

        app = FastAPI()
        register_user_pages(app, render=lambda *a, **k: None, require_admin=lambda: staff, get_db=get_db)
        nonce = secrets.token_hex(8)
        with patch("app.services.manual_adjust_notices.schedule_customer_notice") as schedule:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                for _ in range(2):
                    resp = await client.post(
                        "/users/1/wallet-credit",
                        data={
                            "amount": "2000",
                            "mode": "credit",
                            "note": "idem note",
                            "nonce": nonce,
                        },
                    )
                    self.assertEqual(resp.status_code, 303)
                    self.assertIn("ok=", resp.headers["location"])
        sent = [c for c in schedule.call_args_list if not c.kwargs.get("replayed")]
        self.assertEqual(len(sent), 1)
        async with self.Session() as session:
            self.assertEqual(int((await session.get(BotUser, 1)).wallet_balance or 0), 12_000)


class PlatformWalletRejectBadAmountTests(unittest.TestCase):
    def test_parse_rejects_bool_nan_negative(self):
        from app.services.bot_user_admin import (
            _require_admin_wallet_amount,
            parse_admin_wallet_amount,
        )

        for raw in ("-1000", "NaN", "12.5", "1e3", "0"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    parse_admin_wallet_amount(raw)
        for amount in (True, False, 1.5, float("nan")):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    _require_admin_wallet_amount(amount)
        self.assertEqual(_require_admin_wallet_amount(-5), -5)  # type gate only
        with self.assertRaises(ValueError):
            parse_admin_wallet_amount("-5")


class WalletIdempotencyCommitFalseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.db import Base
        import app.db.models  # noqa: F401
        from app.db.models import BotUser, Role

        self._tmpdir = tempfile.TemporaryDirectory()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add(
                BotUser(
                    id=1,
                    telegram_id=101,
                    referral_code="u1",
                    role=Role.USER.value,
                    wallet_balance=10_000,
                )
            )
            await session.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self._tmpdir.cleanup()

    async def test_idempotency_key_rejected_when_commit_false(self):
        from app.db.models import BotUser, WalletTransaction
        from app.services.wallet import credit_wallet, debit_wallet
        from sqlalchemy import func, select

        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            # Unrelated pending work in the caller's unit of work.
            session.add(
                WalletTransaction(
                    user_id=1,
                    amount=1,
                    balance_after=10_001,
                    reason="pending-marker",
                    reseller_id=None,
                )
            )
            with self.assertRaises(ValueError) as ctx:
                await credit_wallet(
                    session,
                    user,
                    1_000,
                    "keyed",
                    commit=False,
                    idempotency_key="admin_wallet:p:1:credit:deadbeefdeadbeef",
                )
            self.assertIn("commit=True", str(ctx.exception))
            with self.assertRaises(ValueError):
                await debit_wallet(
                    session,
                    user,
                    1_000,
                    "keyed",
                    commit=False,
                    idempotency_key="admin_wallet:p:1:debit:deadbeefdeadbeef",
                )
            # Caller transaction still open — pending marker can still commit.
            await session.commit()
            count = await session.scalar(
                select(func.count()).select_from(WalletTransaction).where(
                    WalletTransaction.reason == "pending-marker"
                )
            )
            await session.refresh(user)
        self.assertEqual(int(count or 0), 1)
        self.assertEqual(int(user.wallet_balance or 0), 10_000)
