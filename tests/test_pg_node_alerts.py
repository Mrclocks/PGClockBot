"""Owner alerts when a PasarGuard node goes down or comes back."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.services import pg_node_alerts as alerts
from app.services.users import clear_settings_cache, get_setting, set_setting
from tests.postgres_support import scoped_async_engine

START = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _node(node_id: int, status: str, name: str | None = None) -> dict:
    return {"id": node_id, "name": name or f"node-{node_id}", "status": status, "message": "dial 10.0.0.7: secret"}


class NodeAlertTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from app.db import Base
        import app.db.models  # noqa: F401

        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        clear_settings_cache()
        self.sent: list[str] = []
        self.panel = MagicMock(request=AsyncMock(return_value={"nodes": []}))

        async def fake_send(text: str, **_kwargs: object) -> int:
            self.sent.append(text)
            return 1

        for target, replacement in (("send_to_owners", fake_send), ("get_pg", lambda: self.panel)):
            patcher = patch.object(alerts, target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()

    async def check(self, seconds: int, *nodes: dict) -> None:
        self.panel.request.side_effect = None
        self.panel.request.return_value = {"nodes": list(nodes), "total": len(nodes)}
        async with self.Session() as session:
            await alerts.check_nodes(session, now=START + timedelta(seconds=seconds))

    async def test_a_node_that_stays_down_is_announced_once_with_the_connected_count(self) -> None:
        for seconds in (0, 60, 120, 180, 4000):
            await self.check(seconds, _node(1, "error", "آلمان <1>"), _node(2, "connected"), _node(3, "disabled"))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("نود پاسارگارد قطع شد", self.sent[0])
        self.assertIn("آلمان &lt;1&gt;", self.sent[0])
        self.assertIn("1 از 2", self.sent[0])
        self.assertNotIn("secret", self.sent[0])

    async def test_a_short_restart_is_silent(self) -> None:
        await self.check(0, _node(1, "error"))
        await self.check(60, _node(1, "connecting"))
        await self.check(110, _node(1, "connected"))
        await self.check(170, _node(1, "error"))
        await self.check(230, _node(1, "connected"))
        self.assertEqual(self.sent, [])

    async def test_recovery_is_announced_once_after_it_holds(self) -> None:
        await self.check(0, _node(1, "error"))
        await self.check(120, _node(1, "error"))
        await self.check(180, _node(1, "connected"))
        self.assertEqual(len(self.sent), 1)
        await self.check(240, _node(1, "connected"))
        await self.check(300, _node(1, "connected"))
        self.assertEqual(len(self.sent), 2)
        self.assertIn("دوباره وصل شد", self.sent[1])

    async def test_a_flapping_node_is_held_back_then_announced_if_still_down(self) -> None:
        for seconds, status in ((0, "error"), (120, "error"), (180, "connected"), (240, "connected"),
                                (300, "error"), (420, "error"), (1000, "error")):
            await self.check(seconds, _node(1, status))
        self.assertEqual(len(self.sent), 2)
        await self.check(120 + alerts.THROTTLE_SEC, _node(1, "error"))
        self.assertEqual(len(self.sent), 3)

    async def test_nodes_down_together_share_one_message(self) -> None:
        for seconds in (0, 120):
            await self.check(seconds, _node(1, "error"), _node(2, "limited"), _node(3, "connecting"))
        self.assertEqual(len(self.sent), 1)
        for name in ("node-1", "node-2", "node-3"):
            self.assertIn(name, self.sent[0])

    async def test_a_node_disabled_or_deleted_while_down_ends_without_a_message(self) -> None:
        for seconds in (0, 120):
            await self.check(seconds, _node(1, "error"), _node(2, "error"))
        await self.check(180, _node(1, "disabled"))
        await self.check(400, _node(1, "connected"))
        self.assertEqual(len(self.sent), 1)

    async def test_an_unreachable_panel_changes_nothing(self) -> None:
        await self.check(0, _node(1, "connected"))
        self.panel.request.side_effect = httpx.ConnectError("down")
        async with self.Session() as session:
            self.assertIsNone(await alerts.check_nodes(session, now=START + timedelta(seconds=600)))
        self.assertEqual(self.sent, [])

    async def test_switched_off_reads_nothing_and_forgets_the_outage(self) -> None:
        for seconds in (0, 120):
            await self.check(seconds, _node(1, "error"))
        async with self.Session() as session:
            await set_setting(session, alerts.SETTING_KEY, "0")
        self.panel.request.reset_mock()
        await self.check(180, _node(1, "connected"))
        self.panel.request.assert_not_awaited()
        async with self.Session() as session:
            self.assertEqual(await get_setting(session, alerts.STATE_KEY, ""), "{}")
            await set_setting(session, alerts.SETTING_KEY, "1")
        await self.check(240, _node(1, "connected"))
        self.assertEqual(len(self.sent), 1)

    async def test_two_checks_at_once_announce_an_outage_once(self) -> None:
        await self.check(0, _node(1, "error"))
        await asyncio.gather(*(self.check(120, _node(1, "error")) for _ in range(4)))
        self.assertEqual(len(self.sent), 1)

    async def test_a_damaged_saved_state_starts_over(self) -> None:
        async with self.Session() as session:
            await set_setting(session, alerts.STATE_KEY, '{"1": {"down_since": "soon", "notified": false}, "2": 5}')
        await self.check(0, _node(1, "error"))
        await self.check(120, _node(1, "error"))
        self.assertEqual(len(self.sent), 1)


class NodeAlertButtonTests(unittest.TestCase):
    def test_the_alert_opens_the_nodes_list_under_the_notice(self) -> None:
        self.assertEqual(alerts.nodes_markup().inline_keyboard[0][0].callback_data, "nto:adm:pg:nodes")


if __name__ == "__main__":
    unittest.main()
