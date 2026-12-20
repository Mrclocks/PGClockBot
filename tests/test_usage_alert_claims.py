"""Each low-time / low-volume alert goes out once, even when two alert runs overlap."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Role, UserService
from app.jobs import scheduler
from app.services.usage_alert_rich import UsageFacts
from app.services.usage_alerts import ALERT_TIME, ALERT_TRAFFIC, AlertExtras, claim_usage_alerts
from tests.postgres_support import scoped_async_engine


class UsageAlertClaimTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            self.user = BotUser(id=1, telegram_id=5501, referral_code="AL5501", role=Role.USER.value)
            session.add(self.user)
            await session.flush()
            session.add_all([
                UserService(id=10, bot_user_id=1, pg_user_id=1, pg_username="a", subscription_token="t10"),
                UserService(id=11, bot_user_id=1, pg_user_id=2, pg_username="b", subscription_token="t11"),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _flags(self, service_id: int) -> tuple[bool, bool]:
        async with self.Session() as session:
            svc = await session.get(UserService, service_id)
            return bool(svc.notified_expire), bool(svc.notified_traffic)

    async def test_overlapping_runs_claim_each_alert_once(self) -> None:
        async def claim() -> set[int]:
            async with self.Session() as session:
                won = await claim_usage_alerts(session, ALERT_TIME, [10, 11])
                await session.commit()
                return won

        first, second = await asyncio.gather(claim(), claim())
        self.assertEqual(first | second, {10, 11})
        self.assertEqual(first & second, set())
        self.assertEqual(await self._flags(10), (True, False))

    def _pending(self, service: UserService, kind: str, bot: MagicMock) -> scheduler._PendingAlert:
        facts = UsageFacts(service_id=int(service.id), service_name="a", expire=None, traffic=None)
        return scheduler._PendingAlert(kind, service, self.user, bot, {}, facts, AlertExtras())

    async def test_a_failed_send_is_released_for_the_next_run(self) -> None:
        bot = MagicMock()
        sent_message = MagicMock()
        send = AsyncMock(side_effect=[sent_message, RuntimeError("telegram timed out")])
        async with self.Session() as session:
            svc_a, svc_b = await session.get(UserService, 10), await session.get(UserService, 11)
            pending = [self._pending(svc_a, ALERT_TIME, bot), self._pending(svc_b, ALERT_TRAFFIC, bot)]
            with patch.object(scheduler, "send_usage_alert", send):
                sent = await scheduler._send_claimed_alerts(session, pending, now=MagicMock())
            await session.commit()

        self.assertEqual([key for _bot, key, _msg in sent], ["usage:time:10"])
        self.assertEqual(await self._flags(10), (True, False))
        self.assertEqual(await self._flags(11), (False, False))

    async def test_an_alert_another_run_already_claimed_is_not_sent(self) -> None:
        async with self.Session() as other:
            await claim_usage_alerts(other, ALERT_TIME, [10])
            await other.commit()
        send = AsyncMock()
        async with self.Session() as session:
            svc = await session.get(UserService, 10)
            with patch.object(scheduler, "send_usage_alert", send):
                sent = await scheduler._send_claimed_alerts(
                    session, [self._pending(svc, ALERT_TIME, MagicMock())], now=MagicMock()
                )
        self.assertEqual(sent, [])
        send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
