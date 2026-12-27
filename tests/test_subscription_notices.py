"""A representative, its owner and its sub-shops hear that its subscription is ending."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.db.models import BotUser, PgAdminSubscription, ResellerProfile
from app.services.pg_admin_subscription import run_subscription_expiry_tick
from app.services.representative_child_period import tell_ended_children
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member

ADMIN_CHAT = 777


class SubscriptionNoticeTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            self.parent = await add_member(session, "rep_one")
            self.child = await add_member(session, "sub_one", parent_id=self.parent.principal_id)
            (await session.get(BotUser, self.parent.shop_id)).telegram_id = 101
            (await session.get(BotUser, self.child.shop_id)).telegram_id = 202
            await session.commit()
        self.send = AsyncMock()
        self.panel = AsyncMock()
        self.panel.get_users.return_value = {"users": []}
        for target in (
            patch("app.services.billing_alerts._send", new=self.send),
            patch("app.services.billing_alerts.get_settings", return_value=SimpleNamespace(admin_ids=[ADMIN_CHAT])),
            patch("app.services.pasarguard.get_pg", return_value=self.panel),
        ):
            target.start()
            self.addCleanup(target.stop)

    async def _ends_in(self, member: Member, delta: timedelta) -> None:
        async with self.Session() as session:
            sub = await session.scalar(
                PgAdminSubscription.__table__.select().where(PgAdminSubscription.pg_username == member.pg_username)
            )
            row = await session.get(PgAdminSubscription, sub)
            row.expires_at = datetime.now(timezone.utc) + delta
            await session.commit()

    async def _tick(self) -> dict[str, int]:
        async with self.Session() as session:
            return await run_subscription_expiry_tick(session)

    def _chats(self) -> list[int]:
        return sorted(chat for call in self.send.await_args_list for chat in call.args[2])

    async def test_a_warning_reaches_everyone_it_concerns_once(self) -> None:
        await self._ends_in(self.parent, timedelta(days=2))
        self.assertEqual((await self._tick())["warned"], 1)
        self.assertEqual((await self._tick())["warned"], 0)
        self.assertEqual(self._chats(), [101, 202, ADMIN_CHAT])

    async def test_a_sub_shop_from_before_shares_is_not_told_it_will_stop(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.child.profile_id)).shares_parent_package = False
            await session.commit()
        await self._ends_in(self.parent, timedelta(days=2))
        await self._tick()
        self.assertEqual(self._chats(), [101, ADMIN_CHAT])

    async def test_nothing_is_sent_while_the_end_is_far_or_the_shop_pays_per_use(self) -> None:
        await self._ends_in(self.parent, timedelta(days=20))
        await self._tick()
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.parent.profile_id)).billing_mode = "payg"
            await session.commit()
        await self._ends_in(self.parent, timedelta(days=1))
        await self._tick()
        self.send.assert_not_awaited()

    async def test_the_end_itself_is_announced_even_when_telegram_fails(self) -> None:
        await self._ends_in(self.parent, timedelta(days=-1))
        await self._ends_in(self.child, timedelta(days=-1))
        self.send.side_effect = RuntimeError("telegram is down")
        stats = await self._tick()
        self.assertEqual((stats["expired"], stats["errors"]), (1, 0))
        self.assertTrue(self.send.await_count)

    async def test_the_own_end_of_a_sub_shop_is_announced_once_even_when_telegram_fails(self) -> None:
        await self._ends_in(self.child, timedelta(days=-1))
        self.send.side_effect = RuntimeError("telegram is down")
        self.assertEqual((await self._tick())["expired"], 0)
        self.assertEqual([await tell_ended_children(self.Session), await tell_ended_children(self.Session)], [1, 0])
        self.assertTrue(self.send.await_count)
