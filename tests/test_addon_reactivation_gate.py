"""A customer cannot buy an add-on pack that leaves an ended service ended."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, Plan, ServiceAddonPack, UserService
from app.services.service_addon_eligibility import (
    RENEW_REQUIRED_MESSAGE,
    TIME_ENDED_MESSAGE,
    VOLUME_ENDED_MESSAGE,
    ServiceEnded,
    addon_refusal,
    ended_from_cache,
    ended_from_panel,
)
from app.services.service_addons import create_addon_order, preview_addon
from tests.postgres_support import add_rows, scoped_async_engine

GB = 1024**3
DAY = 86400
VOLUME_PACK_ID = 1
TIME_PACK_ID = 2


class AddonRefusalTests(unittest.TestCase):
    def test_active_service_accepts_both_packs(self) -> None:
        ended = ServiceEnded(time_ended=False, volume_ended=False)
        self.assertIsNone(addon_refusal(is_volume_pack=True, ended=ended))
        self.assertIsNone(addon_refusal(is_volume_pack=False, ended=ended))

    def test_time_ended_refuses_volume_pack_only(self) -> None:
        ended = ServiceEnded(time_ended=True, volume_ended=False)
        self.assertEqual(addon_refusal(is_volume_pack=True, ended=ended), TIME_ENDED_MESSAGE)
        self.assertIsNone(addon_refusal(is_volume_pack=False, ended=ended))

    def test_volume_ended_refuses_time_pack_only(self) -> None:
        ended = ServiceEnded(time_ended=False, volume_ended=True)
        self.assertEqual(addon_refusal(is_volume_pack=False, ended=ended), VOLUME_ENDED_MESSAGE)
        self.assertIsNone(addon_refusal(is_volume_pack=True, ended=ended))

    def test_both_ended_asks_for_renewal(self) -> None:
        ended = ServiceEnded(time_ended=True, volume_ended=True)
        self.assertEqual(addon_refusal(is_volume_pack=True, ended=ended), RENEW_REQUIRED_MESSAGE)
        self.assertEqual(addon_refusal(is_volume_pack=False, ended=ended), RENEW_REQUIRED_MESSAGE)


class EndedFromPanelTests(unittest.TestCase):
    NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)

    def ended(self, **info: object) -> ServiceEnded:
        base: dict[str, object] = {"status": "active", "data_limit": 10 * GB, "used_traffic": GB}
        return ended_from_panel({**base, **info}, now=self.NOW)

    def test_panel_status_marks_the_ended_resource(self) -> None:
        self.assertEqual(self.ended(status="expired"), ServiceEnded(time_ended=True, volume_ended=False))
        self.assertEqual(self.ended(status="limited"), ServiceEnded(time_ended=False, volume_ended=True))

    def test_past_expiry_and_used_up_volume_count_before_the_panel_flips_status(self) -> None:
        past = int((self.NOW - timedelta(hours=1)).timestamp())
        self.assertTrue(self.ended(expire=past).time_ended)
        self.assertTrue(self.ended(used_traffic=10 * GB).volume_ended)

    def test_unlimited_volume_and_no_expiry_never_end(self) -> None:
        self.assertEqual(
            self.ended(data_limit=0, used_traffic=500 * GB, expire=0),
            ServiceEnded(time_ended=False, volume_ended=False),
        )

    def test_unsynced_cache_is_not_treated_as_ended(self) -> None:
        service = UserService(quota_expire_at=self.NOW - timedelta(days=3), quota_synced_at=None)
        self.assertEqual(ended_from_cache(service, now=self.NOW), ServiceEnded(False, False))


class AddonOrderGateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def seed(self, session, *, expire_at: datetime, volume_exhausted: bool) -> UserService:
        now = datetime.now(timezone.utc)
        await add_rows(
            session,
            [
                BotUser(id=1, telegram_id=1, referral_code="a"),
                Plan(id=1, name="base", price=1000, duration_days=30),
                ServiceAddonPack(id=VOLUME_PACK_ID, name="vol", kind="volume", amount=10, price=500, is_general=True),
                ServiceAddonPack(id=TIME_PACK_ID, name="time", kind="duration", amount=30, price=700, is_general=True),
                UserService(
                    id=10,
                    bot_user_id=1,
                    plan_id=1,
                    pg_username="u1",
                    pg_user_id=1,
                    quota_synced_at=now,
                    quota_expire_at=expire_at,
                    quota_data_limit_bytes=20 * GB,
                    volume_exhausted_at=now if volume_exhausted else None,
                ),
            ],
        )
        await session.commit()
        return await session.get(UserService, 10)

    async def order(self, session, service: UserService, pack_id: int, **kwargs: object) -> Order:
        pack = await session.get(ServiceAddonPack, pack_id)
        return await create_addon_order(session, user_id=1, service=service, pack=pack, commit=False, **kwargs)

    async def test_expired_service_refuses_volume_pack_and_creates_no_order(self) -> None:
        async with self.Session() as session:
            service = await self.seed(
                session, expire_at=datetime.now(timezone.utc) - timedelta(days=2), volume_exhausted=False
            )
            with self.assertRaisesRegex(ValueError, "زمان این سرویس تمام شده"):
                await self.order(session, service, VOLUME_PACK_ID)
            self.assertEqual((await session.scalars(Order.__table__.select())).all(), [])
            time_order = await self.order(session, service, TIME_PACK_ID)
            self.assertEqual(time_order.amount, 700)

    async def test_limited_service_refuses_time_pack(self) -> None:
        async with self.Session() as session:
            service = await self.seed(
                session, expire_at=datetime.now(timezone.utc) + timedelta(days=10), volume_exhausted=True
            )
            with self.assertRaisesRegex(ValueError, "حجم این سرویس تمام شده"):
                await self.order(session, service, TIME_PACK_ID)
            volume_order = await self.order(session, service, VOLUME_PACK_ID)
            self.assertEqual(volume_order.amount, 500)

    async def test_automation_may_buy_each_due_pack_of_a_fully_ended_service(self) -> None:
        async with self.Session() as session:
            service = await self.seed(
                session, expire_at=datetime.now(timezone.utc) - timedelta(days=1), volume_exhausted=True
            )
            with self.assertRaisesRegex(ValueError, "تمدید"):
                await self.order(session, service, TIME_PACK_ID)
            order = await self.order(session, service, TIME_PACK_ID, check_reactivation=False)
            self.assertEqual(order.amount, 700)

    async def test_preview_refuses_using_the_live_panel_status(self) -> None:
        async with self.Session() as session:
            # The cache still says active; the panel already reports the service expired.
            service = await self.seed(
                session, expire_at=datetime.now(timezone.utc) + timedelta(days=5), volume_exhausted=False
            )
            pg = MagicMock()
            pg.get_user_by_id = AsyncMock(
                return_value={
                    "status": "expired",
                    "expire": int(time.time()) - DAY,
                    "data_limit": 20 * GB,
                    "used_traffic": GB,
                }
            )
            pack = await session.get(ServiceAddonPack, VOLUME_PACK_ID)
            with (
                patch("app.services.orders._shop_reseller_id", return_value=None),
                patch("app.services.pasarguard.get_pg", return_value=pg),
            ):
                with self.assertRaisesRegex(ValueError, "زمان این سرویس تمام شده"):
                    await preview_addon(session, user_id=1, service=service, pack=pack)
                time_pack = await session.get(ServiceAddonPack, TIME_PACK_ID)
                preview = await preview_addon(session, user_id=1, service=service, pack=time_pack)
            self.assertIn("request_key", preview)


if __name__ == "__main__":
    unittest.main()
