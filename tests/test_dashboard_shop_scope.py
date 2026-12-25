"""The dashboard shows a shop only its own totals, rows and bot; the platform sees only platform rows.

A bot probe never falls back to the platform bot's token.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.home_pages import _shop_bot_probe
from app.config import get_settings
from app.db import Base
from app.db.models import BotUser, Order, Payment, ResellerProfile
from app.services.bot_link import SHARED_TOKEN, TOKEN_MISSING
from app.services.bot_overview import recent_rows, shop_bot_token, shop_totals, viewer_of
from app.services.home_overview import check_bot_connection
from app.services.secret_box import seal_bot_token
from tests.postgres_support import add_rows, scoped_async_engine

SHOP, OTHER_SHOP = 5, 6
SHOP_TOKEN, OTHER_TOKEN, PLATFORM_TOKEN = "5005:shop-token", "6006:other-token", "1001:platform-token"
OWNER = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "org_parent_id": None}
SHOP_STAFF = {"role": "reseller", "bot_user_id": SHOP, "permissions": ["dashboard", "orders", "payments"]}


class DashboardShopScopeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        rows: list = [
            BotUser(id=SHOP, telegram_id=5005, referral_code="s5", role="reseller"),
            BotUser(id=OTHER_SHOP, telegram_id=6006, referral_code="s6", role="reseller"),
            ResellerProfile(user_id=SHOP, is_active=True, bot_token=seal_bot_token(SHOP_TOKEN)),
            ResellerProfile(user_id=OTHER_SHOP, is_active=True, bot_token=seal_bot_token(OTHER_TOKEN)),
            BotUser(id=10, telegram_id=7010, referral_code="c10", reseller_id=SHOP),
            BotUser(id=20, telegram_id=7020, referral_code="c20", reseller_id=OTHER_SHOP),
            BotUser(id=30, telegram_id=7030, referral_code="c30"),
        ]
        for order_id, (user_id, shop, amount) in enumerate(((10, SHOP, 100), (20, OTHER_SHOP, 200), (30, None, 300)), 1):
            rows += [
                Order(id=order_id, user_id=user_id, reseller_id=shop, amount=amount, status="delivered"),
                Payment(id=order_id, user_id=user_id, order_id=order_id, amount=amount, status="pending",
                        receipt_file_id="r"),
            ]
        async with self.Session() as session:
            await add_rows(session, rows)
            await session.commit()

    async def rows_seen_by(self, staff: dict) -> tuple[set[int], set[int]]:
        async with self.Session() as session:
            payments, orders = await recent_rows(session, viewer_of(staff))
        return {int(p.id) for p in payments}, {int(o.id) for o in orders}

    async def test_a_shop_sees_only_its_own_recent_rows(self) -> None:
        self.assertEqual(await self.rows_seen_by(SHOP_STAFF), ({1}, {1}))

    async def test_the_platform_sees_only_platform_rows(self) -> None:
        self.assertEqual(await self.rows_seen_by(OWNER), ({3}, {3}))

    async def test_a_shop_totals_count_only_its_own_shop(self) -> None:
        async with self.Session() as session:
            totals = await shop_totals(session, viewer_of(SHOP_STAFF))
        self.assertEqual((totals["orders"], totals["revenue"]), (1, 100))

    async def test_each_viewer_probes_only_its_own_bot(self) -> None:
        async with self.Session() as session:
            with patch("app.services.bot_overview.current_setup_values", return_value={"BOT_TOKEN": PLATFORM_TOKEN}):
                self.assertEqual(await shop_bot_token(session, viewer_of(SHOP_STAFF)), SHOP_TOKEN)
                self.assertEqual(await shop_bot_token(session, viewer_of(OWNER)), PLATFORM_TOKEN)


class BotProbeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.probe = AsyncMock(return_value={"ok": True, "error": None, "username": "x", "name": "x"})
        settings = get_settings().model_copy(update={"bot_token": PLATFORM_TOKEN})
        for target, value in (
            ("app.services.home_overview._probe_bot", self.probe),
            ("app.services.home_overview.current_setup_values", lambda: {"BOT_TOKEN": PLATFORM_TOKEN}),
            ("app.config.get_settings", lambda: settings),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_a_missing_token_is_unset_and_never_probes_the_platform_bot(self) -> None:
        for token in (None, "", "  "):
            with self.subTest(token=token):
                self.assertFalse((await check_bot_connection(token))["ok"])
        self.probe.assert_not_awaited()

    async def test_a_shop_using_the_platform_token_is_shown_invalid_without_a_probe(self) -> None:
        for sealed, error in ((seal_bot_token(PLATFORM_TOKEN), SHARED_TOKEN), (None, TOKEN_MISSING)):
            with self.subTest(error=error):
                result = await _shop_bot_probe(SimpleNamespace(bot_token=sealed))
                self.assertEqual((result["ok"], result["error"]), (False, error))
        self.probe.assert_not_awaited()

    async def test_a_shop_bot_is_probed_with_its_own_token(self) -> None:
        await _shop_bot_probe(SimpleNamespace(bot_token=seal_bot_token(SHOP_TOKEN)))
        self.assertEqual(self.probe.await_args.args[0], SHOP_TOKEN)
