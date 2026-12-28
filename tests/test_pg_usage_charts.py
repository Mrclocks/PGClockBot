"""Traffic charts: the last days in Tehran time, only for nodes and admins the account may see."""

from __future__ import annotations

import html
import json
import re
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock

from app.services.pasarguard import PasarGuardClient, PasarGuardError
from app.services.pg_usage_chart import usage_charts, usage_query
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_role_page_access import PgRoleCase, RolePanel
from tests.test_pg_write_routes_authz import RecordingPanel

NOW = datetime(2026, 12, 21, 21, 0, tzinfo=timezone.utc)  # 22 December, 00:30 in Tehran.
GB = 1024**3


def today_series(text: str) -> dict[str, Any]:
    return json.loads(html.unescape(re.search(r"data-trend='([^']*)'", text).group(1)))


class UsageSeriesTests(unittest.TestCase):
    def test_days_are_tehran_days_and_missing_days_are_zero(self) -> None:
        answer = {"stats": {"-1": [
            {"period_start": "2026-12-22T00:00:00+03:30", "total_traffic": 3},
            {"period_start": "2026-12-20T20:30:00Z", "total_traffic": 5},
            {"period_start": "2026-12-15T00:00:00+03:30", "total_traffic": 4},
            {"period_start": "2020-01-01T00:00:00+03:30", "total_traffic": 999},
        ]}}
        week = usage_charts(answer, NOW)[7]
        self.assertEqual([day["value"] for day in week["days"]], [0, 0, 0, 0, 0, 5, 3])
        self.assertEqual(week["days"][-1]["date"], "2026-12-22")
        self.assertEqual((week["total"], week["previous_total"], week["change_pct"]), (8, 4, 100))
        self.assertEqual(usage_charts(answer, NOW)[30]["total"], 12)

    def test_node_traffic_adds_both_directions_of_every_series(self) -> None:
        point = {"period_start": "2026-12-22T00:00:00+03:30", "uplink": 2, "downlink": 3}
        for answer in ({"stats": {"4": [point], "5": [point]}}, [point, point]):
            self.assertEqual(usage_charts(answer, NOW)[7]["total"], 10)

    def test_an_answer_without_figures_is_an_empty_chart(self) -> None:
        for answer in (None, {}, {"stats": None}, {"stats": {"-1": [{"period_start": None, "total_traffic": 3}]}}):
            self.assertFalse(usage_charts(answer, NOW)[30]["has_data"])

    def test_one_bounded_daily_read_covers_whole_tehran_days(self) -> None:
        self.assertEqual(
            usage_query(NOW),
            {"period": "day", "start": "2026-10-24T00:00:00+03:30", "end": "2026-12-23T00:00:00+03:30"},
        )


class UsageCalls:
    def usage_calls(self) -> list[tuple[Any, ...]]:
        return self.__dict__.setdefault("usage", [])

    def _usage(self, *call: Any, start: str, end: str | None = None, **_query: Any) -> dict[str, Any]:
        # PasarGuard fills a missing end in UTC and refuses two zones.
        until = datetime.fromisoformat(end) if end else datetime.now(timezone.utc)
        if until.utcoffset() != datetime.fromisoformat(start).utcoffset():
            raise PasarGuardError("Start and end dates must have the same timezone", status_code=400)
        self.usage_calls().append(call)
        stamp = datetime.now(timezone.utc).isoformat()
        return {"stats": {"-1": [{"period_start": stamp, "total_traffic": 2 * GB, "uplink": 0, "downlink": 0}]}}

    async def get_node(self, node_id: int) -> dict[str, Any]:
        return {"id": node_id, "name": "<b>n3"}

    async def get_node_usage(self, node_id: int, **query: Any) -> Any:
        return self._usage("node", node_id, **query)

    async def get_admin_usage(self, username: str, **query: Any) -> Any:
        return self._usage("admin", username, **query)


class OwnerUsagePanel(UsageCalls, RecordingPanel):
    async def get_current_admin(self) -> dict[str, Any]:
        return {"id": 1, "username": "root", "role": OWNER_ROLE}


class OwnerUsageTests(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_platform_account(OwnerUsagePanel(), {"id": 1, "username": "root", "role": OWNER_ROLE})

    async def test_each_chart_opens_with_its_figures(self) -> None:
        for path in ("/pg/nodes/3/usage", "/pg/admins/ali/usage"):
            with self.subTest(path=path):
                page = await self.get_page(path)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(today_series(page.text)["total"], 2 * GB)
                self.assertNotIn("<b>n3", page.text)
        self.assertEqual(self.panel.usage_calls(), [("node", 3), ("admin", "ali")])

    async def test_the_lists_read_no_usage(self) -> None:
        for path in ("/pg/nodes", "/pg/admins"):
            self.assertEqual((await self.get_page(path)).status_code, 200)
        self.assertEqual(self.panel.usage_calls(), [])

    async def test_a_panel_failure_is_a_safe_message(self) -> None:
        self.panel.get_node_usage = AsyncMock(side_effect=PasarGuardError("secret detail", status_code=500))
        page = await self.get_page("/pg/nodes/3/usage")
        self.assertEqual(page.status_code, 403)
        self.assertNotIn("secret", page.text)


class RoleUsagePanel(UsageCalls, RolePanel):
    """A shop's panel account that answers for usage."""


class RoleUsageTests(PgRoleCase):
    def use_usage(self, permissions: dict[str, Any]) -> None:
        self.use_role(permissions)
        self.panel.__class__ = RoleUsagePanel

    async def test_node_usage_needs_the_stats_permission(self) -> None:
        self.use_usage({"nodes": {"read": True}})
        self.assertNotIn("/pg/nodes/3/usage", (await self.get("/pg/nodes")).text)
        self.assertEqual((await self.get("/pg/nodes/3/usage")).status_code, 403)
        self.use_usage({"nodes": {"read": True, "stats": True}})
        self.panel.get_nodes = AsyncMock(return_value=[{"id": 3, "name": "n3"}])
        self.assertIn("/pg/nodes/3/usage", (await self.get("/pg/nodes")).text)
        self.assertEqual((await self.get("/pg/nodes/3/usage")).status_code, 200)

    async def test_a_shop_never_sees_the_usage_of_an_admin(self) -> None:
        self.use_usage({"users": {"read": True}, "admins": {"read": True}})
        self.assertEqual((await self.get("/pg/admins/rival/usage")).status_code, 303)
        self.assertEqual(self.panel.usage_calls(), [])


class UsageClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_admin_name_stays_one_part_of_the_address(self) -> None:
        client = PasarGuardClient.__new__(PasarGuardClient)
        client.request = AsyncMock(return_value={})
        await client.get_admin_usage("a/../b?x", period="day")
        self.assertEqual(client.request.call_args.args, ("GET", "/api/admin/by-username/a%2F..%2Fb%3Fx/usage"))


if __name__ == "__main__":
    unittest.main()
